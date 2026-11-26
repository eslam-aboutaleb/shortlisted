"""Job fingerprints (spec §3.4): identity across sources.

The property the dedup path needs: the same job posted by
three different sources must produce one fingerprint, URL
variants that differ only in tracking must collapse, and
genuinely different jobs must never collide.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import settings as hyp_settings
from hypothesis import strategies as st

from app.domain.common.text_norm import DEFAULT_NORMALIZER, TextNormalizer
from app.domain.job.fingerprint import (
    JobFingerprint,
    _location_key,
    _title_key,
    canonicalize_url,
)

pytestmark = pytest.mark.unit

FIXED_NOW = datetime(2024, 6, 1, 12, 0, tzinfo=UTC)

#: Characters valid in a URL path (RFC 3986 `pchar` plus
#: "/"): unreserved, sub-delims, ":", "@", "/" and the
#: pct-encoding sign. The "tracking parameters never
#: matter" property holds for well-formed URLs. A raw "?"
#: would start a query, and trailing whitespace would be
#: stripped from the clean URL but not from the one with
#: parameters appended, so both are excluded by construction.
_URL_PATH_ALPHABET = (
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~!$&'()*+,;=:@/%"
)


def test_utm_variants_collapse() -> None:
    base = "https://example.com/jobs/123?utm_source=linkedin&utm_medium=cpc"
    variants = [
        base,
        "https://example.com/jobs/123",
        "https://example.com/jobs/123?utm_campaign=spring&fbclid=abc",
        "https://example.com/jobs/123/?gclid=xyz&ref=mail",
        "https://EXAMPLE.com/jobs/123?source=newsletter#fragment",
        "https://example.com/jobs/123/?utm_term=python&utm_content=body",
    ]
    keys = {canonicalize_url(url) for url in variants}
    assert keys == {"https://example.com/jobs/123"}


def test_query_params_are_sorted_and_kept() -> None:
    assert (
        canonicalize_url("https://example.com/jobs?b=2&a=1")
        == "https://example.com/jobs?a=1&b=2"
    )
    assert (
        canonicalize_url("https://example.com/jobs?a=1&b=2")
        == "https://example.com/jobs?a=1&b=2"
    )


def test_fragment_and_trailing_slash_are_dropped() -> None:
    assert canonicalize_url("https://example.com/jobs/1/#section") == (
        "https://example.com/jobs/1"
    )
    assert canonicalize_url("https://example.com/") == "https://example.com"


def test_host_and_scheme_are_lowercased() -> None:
    assert canonicalize_url("HTTPS://Example.COM/Jobs/1") == (
        "https://example.com/Jobs/1"
    )


def test_scheme_less_url_is_treated_as_https() -> None:
    assert canonicalize_url("example.com/jobs/1") == ("https://example.com/jobs/1")


def test_unicode_whitespace_is_not_stripped_from_the_path() -> None:
    """Only ASCII padding is stripped; U+0085 is part of the URL.

    `str.strip()` would remove U+0085 (NEL) because Python
    counts it as whitespace, so the clean URL would lose its
    last path character while the same URL with tracking
    parameters appended would keep it - the two would then
    fingerprint differently. Only ASCII whitespace is padding.
    """
    clean = canonicalize_url("https://example.com/jobs/\x85")
    noisy = canonicalize_url("https://example.com/jobs/\x85?utm_source=x&fbclid=y")
    assert clean == noisy == "https://example.com/jobs/\x85"
    assert canonicalize_url("  https://example.com/jobs/1 \n") == (
        "https://example.com/jobs/1"
    )


def test_port_is_kept() -> None:
    assert canonicalize_url("https://example.com:8443/jobs/1") == (
        "https://example.com:8443/jobs/1"
    )


def test_primary_fingerprint_is_stable() -> None:
    first = JobFingerprint.primary(
        company="Acme Inc", title="Senior AI Engineer", url="https://acme.com/jobs/1"
    )
    second = JobFingerprint.primary(
        company="ACME", title="senior ai engineer", url="https://acme.com/jobs/1"
    )
    assert first == second


def test_distinct_jobs_have_distinct_fingerprints() -> None:
    same_company = JobFingerprint.primary(
        company="Acme", title="Senior AI Engineer", url="https://acme.com/jobs/1"
    )
    other_title = JobFingerprint.primary(
        company="Acme", title="Junior AI Engineer", url="https://acme.com/jobs/1"
    )
    other_company = JobFingerprint.primary(
        company="Beta", title="Senior AI Engineer", url="https://acme.com/jobs/1"
    )
    other_url = JobFingerprint.primary(
        company="Acme", title="Senior AI Engineer", url="https://acme.com/jobs/2"
    )
    assert len({same_company, other_title, other_company, other_url}) == 4


def test_same_job_via_three_sources_yields_one_fingerprint() -> None:
    """The §3.4.1 property: one job, three sources, one fingerprint."""
    fingerprints = {
        JobFingerprint.primary(
            company="Acme Inc",
            title="Senior AI Engineer",
            url="https://acme.com/jobs/1?utm_source=linkedin",
        ),
        JobFingerprint.primary(
            company="ACME",
            title="Senior AI Engineer",
            url="https://acme.com/jobs/1?fbclid=xyz&utm_campaign=q1",
        ),
        JobFingerprint.primary(
            company="acme",
            title="SENIOR AI ENGINEER",
            url="https://ACME.com/jobs/1/",
        ),
    }
    assert len(fingerprints) == 1


def test_fallback_by_external_id() -> None:
    first = JobFingerprint.by_external_id(
        company="Acme", title="AI Engineer", location="Berlin", external_id="job-1"
    )
    second = JobFingerprint.by_external_id(
        company="Acme Inc",
        title="AI Engineer",
        location="Berlin, Germany",
        external_id="job-1",
    )
    # Location is part of the fallback key: a different location
    # spelling is a different fallback fingerprint.
    assert first != second
    same = JobFingerprint.by_external_id(
        company="Acme Inc",
        title="AI Engineer",
        location="Berlin, Germany",
        external_id="job-1",
    )
    assert second == same


def test_fallback_by_posted_at_buckets_to_the_day() -> None:
    morning = JobFingerprint.by_posted_at(
        company="Acme",
        title="AI Engineer",
        posted_at=datetime(2024, 6, 1, 8, 0, tzinfo=UTC),
    )
    evening = JobFingerprint.by_posted_at(
        company="Acme",
        title="AI Engineer",
        posted_at=datetime(2024, 6, 1, 23, 59, tzinfo=UTC),
    )
    next_day = JobFingerprint.by_posted_at(
        company="Acme",
        title="AI Engineer",
        posted_at=datetime(2024, 6, 2, 0, 1, tzinfo=UTC),
    )
    assert morning == evening
    assert morning != next_day


def test_compute_prefers_the_url() -> None:
    with_url = JobFingerprint.compute(
        company="Acme",
        title="AI Engineer",
        url="https://acme.com/1",
        location="Berlin",
        external_id="job-1",
        posted_at=FIXED_NOW,
    )
    assert with_url == JobFingerprint.primary(
        company="Acme", title="AI Engineer", url="https://acme.com/1"
    )


def test_compute_falls_back_to_external_id_then_posted_at() -> None:
    by_id = JobFingerprint.compute(
        company="Acme",
        title="AI Engineer",
        url=None,
        location="Berlin",
        external_id="job-1",
        posted_at=FIXED_NOW,
    )
    assert by_id == JobFingerprint.by_external_id(
        company="Acme", title="AI Engineer", location="Berlin", external_id="job-1"
    )
    by_date = JobFingerprint.compute(
        company="Acme",
        title="AI Engineer",
        url=None,
        location="Berlin",
        external_id="",
        posted_at=FIXED_NOW,
    )
    assert by_date == JobFingerprint.by_posted_at(
        company="Acme", title="AI Engineer", posted_at=FIXED_NOW
    )


def test_candidates_are_ordered_strongest_first() -> None:
    candidates = JobFingerprint.candidates(
        company="Acme",
        title="AI Engineer",
        url="https://acme.com/1",
        location="Berlin",
        external_id="job-1",
        posted_at=FIXED_NOW,
    )
    assert candidates[0] == JobFingerprint.primary(
        company="Acme", title="AI Engineer", url="https://acme.com/1"
    )
    assert candidates[1] == JobFingerprint.by_external_id(
        company="Acme", title="AI Engineer", location="Berlin", external_id="job-1"
    )
    assert candidates[2] == JobFingerprint.by_posted_at(
        company="Acme", title="AI Engineer", posted_at=FIXED_NOW
    )
    assert len(candidates) == 3


def test_candidates_without_url_or_id() -> None:
    candidates = JobFingerprint.candidates(
        company="Acme",
        title="AI Engineer",
        url="",
        location="Berlin",
        external_id="",
        posted_at=FIXED_NOW,
    )
    assert len(candidates) == 1


@given(
    company=st.text(
        alphabet=st.characters(blacklist_categories=("Cs", "Mn")),
        min_size=1,
        max_size=20,
    ),
    title=st.text(
        alphabet=st.characters(blacklist_categories=("Cs", "Mn")),
        min_size=1,
        max_size=20,
    ),
    path=st.text(
        alphabet=st.characters(blacklist_categories=("Cs", "Mn", "Zs")),
        min_size=1,
        max_size=10,
    ),
)
@hyp_settings(max_examples=200, deadline=None)
def test_fingerprint_is_deterministic(company: str, title: str, path: str) -> None:
    url = f"https://example.com/{path}"
    assert JobFingerprint.primary(
        company=company, title=title, url=url
    ) == JobFingerprint.primary(company=company, title=title, url=url)


@given(
    company=st.text(
        alphabet=st.characters(blacklist_categories=("Cs", "Mn")),
        min_size=1,
        max_size=20,
    ),
    title=st.text(
        alphabet=st.characters(blacklist_categories=("Cs", "Mn")),
        min_size=1,
        max_size=20,
    ),
    path=st.text(alphabet=_URL_PATH_ALPHABET, min_size=1, max_size=10),
    day=st.integers(min_value=1, max_value=28),
)
@hyp_settings(max_examples=200, deadline=None)
def test_utm_noise_never_changes_the_fingerprint(
    company: str, title: str, path: str, day: int
) -> None:
    """Tracking parameters are not identity, so they cannot matter."""
    clean = JobFingerprint.primary(
        company=company, title=title, url=f"https://example.com/{path}"
    )
    noisy = JobFingerprint.primary(
        company=company,
        title=title,
        url=(
            f"https://example.com/{path}?utm_source=x&utm_medium=y&fbclid=z&gclid=w&ref=q&source=r"
        ),
    )
    assert clean == noisy
    # The posted-at fallback must also be insensitive to the time
    # of day within one bucket.
    posted = datetime(2024, 6, day, 12, 0, tzinfo=UTC)
    assert JobFingerprint.by_posted_at(
        company=company, title=title, posted_at=posted
    ) == JobFingerprint.by_posted_at(
        company=company,
        title=title,
        posted_at=posted + timedelta(hours=11),
    )


def test_title_key_uses_the_canonical_normalizer() -> None:
    """One normalizer for every identity key (spec §3.4).

    A title arriving composed (`Café`) and the same title decomposed
    (`Cafe` + U+0301) are the same title, so they must produce the same
    key. Raw `casefold()` + `isalnum()` keeps the combining mark out of
    the alphanumerics but leaves the two spellings different, which
    under-merges the same posting across two sources.
    """
    assert _title_key("Café") == _title_key("Café")
    assert _title_key("Café") == DEFAULT_NORMALIZER.normalize_key("Café")
    # Full-width Latin is a compatibility form of the same letters, so
    # NFKC folds it onto the ASCII spelling.
    fullwidth = "".join(
        chr(ord(ch) + 0xFEE0) if " " <= ch <= "~" else ch for ch in "Senior AI"
    )
    assert _title_key(f"{fullwidth} Engineer") == _title_key("Senior AI Engineer")
    # Invisible marks carry no identity and cannot split a word.
    assert _title_key("Sen\u200bior AI Engineer") == _title_key("Senior AI Engineer")
    assert _title_key("\u202eSenior AI Engineer") == _title_key("Senior AI Engineer")


def test_location_key_uses_the_canonical_normalizer() -> None:
    assert _location_key("Café") == _location_key("Café")
    assert _location_key("Berlin") == DEFAULT_NORMALIZER.normalize_key("Berlin")
    assert _location_key(None) == ""
    assert _location_key("   ") == ""


def test_an_invisible_mark_does_not_split_a_fingerprint() -> None:
    """A zero-width joiner is not identity, so it cannot change one.

    Left in place, an obfuscated title ("Sen\u200bior") computes a
    different fingerprint from the clean one and the same posting
    posted twice never dedups.
    """
    clean = JobFingerprint.primary(
        company="Acme", title="Senior AI Engineer", url="https://acme.com/jobs/1"
    )
    obfuscated = JobFingerprint.primary(
        company="Acme", title="Sen\u200bior AI Engineer", url="https://acme.com/jobs/1"
    )
    assert clean == obfuscated


def test_composed_and_decomposed_titles_share_one_fingerprint() -> None:
    base = JobFingerprint.primary(
        company="Acme", title="Café Engineer", url="https://acme.com/jobs/1"
    )
    decomposed = JobFingerprint.primary(
        company="Acme", title="Café Engineer", url="https://acme.com/jobs/1"
    )
    assert base == decomposed


@given(
    text=st.text(
        alphabet=st.characters(blacklist_categories=("Cs",)), min_size=1, max_size=30
    )
)
@hyp_settings(max_examples=100, deadline=None)
def test_title_and_location_keys_agree_with_the_normalizer(text: str) -> None:
    """Whatever the text, the key is the normalizer's key."""
    assert _title_key(text) == TextNormalizer().normalize_key(text)
    assert _location_key(text) == TextNormalizer().normalize_key(text)


def test_distinct_corpus_never_collides() -> None:
    """A small corpus of realistic postings: no two share a fingerprint."""
    postings = [
        ("Acme", "Senior AI Engineer", "https://acme.com/jobs/ai-1"),
        ("Acme", "Senior AI Engineer", "https://acme.com/jobs/ai-2"),
        ("Acme", "Junior AI Engineer", "https://acme.com/jobs/ai-1"),
        ("Beta", "Senior AI Engineer", "https://acme.com/jobs/ai-1"),
        ("Acme", "Senior ML Engineer", "https://acme.com/jobs/ml-1"),
        ("Acme Inc", "Senior AI Engineer", "https://acme.com/jobs/ai-1"),
    ]
    fingerprints = {
        JobFingerprint.primary(company=c, title=t, url=u) for c, t, u in postings
    }
    # "Acme" and "Acme Inc" normalize to the same company key, so
    # the last posting is the same job as the first: 6 postings,
    # 5 fingerprints.
    assert len(fingerprints) == 5
