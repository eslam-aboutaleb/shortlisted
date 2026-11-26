"""Canonical job keys (Plan 26): one posting, one key, across sources.

The canonical key is the identity of a posting: the company
name folded through recursive suffix stripping and the alias
registry, the title folded and capped at 80 characters with a
hash tail, and the URL canonicalized. Two postings that differ
only in spelling, tracking or case must produce one key, while
two different postings must never collide.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from app.domain.common.text_norm import DEFAULT_NORMALIZER
from app.domain.job.canonical_keys import (
    canonical_company_key,
    canonical_title_key,
    canonical_url_key,
    job_key,
    job_key_audit,
    load_company_aliases,
)

pytestmark = pytest.mark.unit


class TestCanonicalCompanyKey:
    """Company folding: recursive suffix stripping and the alias registry."""

    def test_suffix_stripping(self) -> None:
        assert canonical_company_key("Acme Inc.") == "acme"
        assert canonical_company_key("Acme Inc. Ltd") == "acme"

    def test_recursive_suffix_stripping(self) -> None:
        assert canonical_company_key("Acme Technologies Holdings") == "acme"
        assert canonical_company_key("Acme Digital Systems") == "acme"
        assert canonical_company_key("Acme Corp. Co.") == "acme"

    def test_case_folding(self) -> None:
        assert canonical_company_key("ACME") == "acme"
        # NFKC + casefold keeps diacritics (unlike company_key's
        # NFKD fold), so "CAFÉ" folds to "café", not "cafe".
        assert canonical_company_key("CAFÉ GMBH") == "café"

    def test_alias_registry(self) -> None:
        assert canonical_company_key("Google") == "alphabet"
        assert canonical_company_key("FB") == "meta"
        assert canonical_company_key("Facebook") == "meta"
        assert canonical_company_key("MS") == "microsoft"

    def test_alias_resolves_after_suffix_stripping(self) -> None:
        assert canonical_company_key("Google LLC") == "alphabet"
        assert canonical_company_key("FB, Inc.") == "meta"

    def test_unknown_company_passes_through(self) -> None:
        assert canonical_company_key("Acme") == "acme"
        assert canonical_company_key("Acme Inc.") == "acme"

    def test_blank_name(self) -> None:
        assert canonical_company_key("") == ""
        assert canonical_company_key("   ") == ""


class TestCanonicalTitleKey:
    """Title folding with an 80-character cap and a hash tail."""

    def test_short_title_is_the_normalized_key(self) -> None:
        assert canonical_title_key("Senior AI Engineer") == (
            DEFAULT_NORMALIZER.normalize_key("Senior AI Engineer")
        )

    def test_long_title_is_capped_at_80_plus_hash(self) -> None:
        title = "a" * 100
        key = canonical_title_key(title)
        assert len(key) == 80 + 1 + 8
        assert key[:80] == "a" * 80
        assert key[80] == "_"
        assert key[81:] == hashlib.sha256(title.encode()).hexdigest()[:8]

    def test_long_titles_sharing_a_prefix_do_not_collide(self) -> None:
        shared = "a" * 80
        first = canonical_title_key(shared + "x" * 20)
        second = canonical_title_key(shared + "y" * 20)
        assert first != second
        assert first[:80] == second[:80] == "a" * 80

    def test_full_width_and_invisible_marks_fold_away(self) -> None:
        fullwidth = "".join(
            chr(ord(ch) + 0xFEE0) if " " <= ch <= "~" else ch for ch in "Senior AI"
        )
        assert canonical_title_key(f"{fullwidth} Engineer") == canonical_title_key(
            "Senior AI Engineer"
        )
        assert canonical_title_key("Sen​ior AI") == canonical_title_key("Senior AI")


class TestCanonicalUrlKey:
    """URL canonicalization: tracking out, identity kept."""

    def test_tracking_parameters_are_dropped(self) -> None:
        noisy = (
            "https://example.com/jobs/1?utm_source=linkedin&utm_medium=cpc&fbclid=abc"
        )
        assert canonical_url_key(noisy) == "https://example.com/jobs/1"

    def test_host_and_scheme_are_lowercased(self) -> None:
        assert canonical_url_key("HTTPS://Example.COM/Jobs/1") == (
            "https://example.com/Jobs/1"
        )

    def test_query_is_sorted(self) -> None:
        assert canonical_url_key("https://example.com/jobs?b=2&a=1") == (
            "https://example.com/jobs?a=1&b=2"
        )

    def test_fragment_and_trailing_slash_are_dropped(self) -> None:
        assert canonical_url_key("https://example.com/jobs/1/#section") == (
            "https://example.com/jobs/1"
        )

    def test_scheme_less_url_is_treated_as_https(self) -> None:
        assert canonical_url_key("example.com/jobs/1") == "https://example.com/jobs/1"

    def test_non_tracking_query_is_kept(self) -> None:
        assert canonical_url_key("https://example.com/jobs?lang=en") == (
            "https://example.com/jobs?lang=en"
        )


class TestJobKey:
    """The canonical job key: stable, and independent of the source."""

    def test_stability(self) -> None:
        first = job_key("Acme Inc.", "Senior AI Engineer", "https://acme.com/jobs/1")
        second = job_key("Acme Inc.", "Senior AI Engineer", "https://acme.com/jobs/1")
        assert first == second

    def test_same_posting_from_different_sources_dedups(self) -> None:
        postings = [
            (
                "Acme Inc.",
                "Senior AI Engineer",
                "https://acme.com/jobs/1?utm_source=linkedin",
            ),
            (
                "ACME",
                "SENIOR AI ENGINEER",
                "https://ACME.com/jobs/1/?fbclid=xyz&gclid=w",
            ),
            ("acme", "Senior AI Engineer", "https://acme.com/jobs/1"),
        ]
        assert (
            len({job_key(company, title, url) for company, title, url in postings}) == 1
        )

    def test_alias_company_dedups_with_canonical_name(self) -> None:
        assert job_key("Google", "AI Engineer", "https://google.com/jobs/1") == job_key(
            "Alphabet", "AI Engineer", "https://google.com/jobs/1"
        )

    def test_distinct_postings_have_distinct_keys(self) -> None:
        keys = {
            job_key("Acme", "Senior AI Engineer", "https://acme.com/jobs/1"),
            job_key("Acme", "Junior AI Engineer", "https://acme.com/jobs/1"),
            job_key("Beta", "Senior AI Engineer", "https://acme.com/jobs/1"),
            job_key("Acme", "Senior AI Engineer", "https://acme.com/jobs/2"),
        }
        assert len(keys) == 4


class TestJobKeyAudit:
    """The audit helper: group existing fingerprints by canonical key."""

    def test_groups_duplicates(self) -> None:
        records = [
            {
                "company": "Acme Inc.",
                "title": "AI Engineer",
                "url": "https://acme.com/1",
            },
            {"company": "ACME", "title": "AI Engineer", "url": "https://acme.com/1"},
            {"company": "Beta", "title": "AI Engineer", "url": "https://acme.com/1"},
        ]
        report = job_key_audit(records)
        assert len(report) == 3
        assert report[0]["job_key"] == report[1]["job_key"]
        assert report[0]["job_key"] != report[2]["job_key"]
        assert report[0]["occurrences"] == 2
        assert report[0]["duplicate"] is True
        assert report[1]["duplicate"] is True
        assert report[2]["occurrences"] == 1
        assert report[2]["duplicate"] is False

    def test_rows_carry_the_canonical_keys(self) -> None:
        report = job_key_audit(
            [
                {
                    "company": "Acme Inc.",
                    "title": "AI Engineer",
                    "url": "https://acme.com/1",
                }
            ]
        )
        assert report[0]["company_key"] == "acme"
        assert report[0]["title_key"] == DEFAULT_NORMALIZER.normalize_key("AI Engineer")
        assert report[0]["url_key"] == "https://acme.com/1"

    def test_rows_keep_the_original_fields(self) -> None:
        record = {
            "id": "job-1",
            "company": "Acme",
            "title": "AI Engineer",
            "url": "https://acme.com/1",
        }
        report = job_key_audit([record])
        assert report[0]["id"] == "job-1"

    def test_empty_input(self) -> None:
        assert job_key_audit([]) == []


class TestLoadCompanyAliases:
    """The alias registry loads from config/company_aliases.json."""

    def test_default_aliases(self) -> None:
        aliases = load_company_aliases()
        assert aliases["google"] == "alphabet"
        assert aliases["fb"] == "meta"
        assert aliases["facebook"] == "meta"
        assert aliases["ms"] == "microsoft"
        assert aliases["amazon"] == "amazoncom"
        assert aliases["aws"] == "amazoncom"

    def test_returns_a_copy(self) -> None:
        first = load_company_aliases()
        first["injected"] = "boom"
        assert "injected" not in load_company_aliases()

    def test_loads_from_a_custom_path(self, tmp_path: Path) -> None:
        path = tmp_path / "aliases.json"
        path.write_text('{"bigco": "megacorp"}', encoding="utf-8")
        assert load_company_aliases(path) == {"bigco": "megacorp"}


def test_fingerprint_primary_is_the_canonical_job_key() -> None:
    """JobFingerprint.primary is the canonical job key (Plan 26)."""
    from app.domain.job.fingerprint import JobFingerprint

    assert JobFingerprint.primary(
        company="Acme Inc.", title="Senior AI Engineer", url="https://acme.com/jobs/1"
    ) == job_key("Acme Inc.", "Senior AI Engineer", "https://acme.com/jobs/1")


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Acme Inc.", "acme"),
        ("Acme Inc. Ltd", "acme"),
        ("Google", "alphabet"),
        ("FB", "meta"),
    ],
)
def test_canonical_company_key_parametrized(name: str, expected: str) -> None:
    assert canonical_company_key(name) == expected
