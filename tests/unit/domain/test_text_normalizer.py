"""Text normalisation: the property the whole dedup path depends on."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import settings as hyp_settings
from hypothesis import strategies as st

from app.domain.common.text_norm import (
    JobStatus,
    Seniority,
    TextNormalizer,
    stable_hash,
)

pytestmark = pytest.mark.unit

# Variants that must collapse to one canonical key. Note that
# "Sr. Backend Engineer (m/f/d)" is deliberately absent: it is a different
# title, and normalisation must not erase the distinction.
SAMPLES = [
    "Senior Backend Engineer",
    "senior   backend    engineer",
    "SENIOR BACKEND ENGINEER",
    "Senior BackendEngineer",
    "Senior-Backend-Engineer",
    "Senior—Backend—Engineer",
    "  Senior Backend Engineer  ",
]


@pytest.mark.parametrize("text", SAMPLES)
def test_normalize_is_idempotent_on_repeats(text: str) -> None:
    normalizer = TextNormalizer()
    once = normalizer.normalize(text)
    assert normalizer.normalize(once) == once


@hyp_settings(max_examples=200, deadline=None)
@given(
    text=st.text(
        alphabet=st.characters(blacklist_categories=("Cs",)), min_size=0, max_size=120
    )
)
def test_normalize_is_idempotent_property(text: str) -> None:
    """normalize(normalize(x)) == normalize(x) for arbitrary unicode.

    This is the invariant that makes fingerprints stable. If it ever breaks,
    re-importing the same posting creates a duplicate row and the dashboard
    quietly fills with copies.
    """
    normalizer = TextNormalizer()
    once = normalizer.normalize(text)
    assert normalizer.normalize(once) == once


@hyp_settings(max_examples=200, deadline=None)
@given(
    left=st.text(max_size=60),
    right=st.text(max_size=60),
)
def test_normalize_key_is_idempotent_property(left: str, right: str) -> None:
    normalizer = TextNormalizer()
    once = normalizer.normalize_key(left)
    assert normalizer.normalize_key(once) == once


def test_equivalent_titles_normalize_together() -> None:
    normalizer = TextNormalizer()
    variants = [normalizer.normalize_key(t) for t in SAMPLES]
    assert len(set(variants)) == 1, f"expected one canonical key, got {set(variants)}"


def test_normalize_strips_invisible_and_control_marks() -> None:
    """Obfuscated text must not defeat dedup.

    Each mark is built from explicit ``chr()`` calls on purpose: a run-on escape
    such as ``"\u00be"`` is U+00BE, not a soft hyphen, and silently changes what
    the test is asserting.
    """
    normalizer = TextNormalizer()
    marks = ["\u00ad", "\u202e", "\u200d", "\u200b", "\ufeff"]
    obscured = "Back" + "".join(marks) + "end"
    assert normalizer.normalize(obscured) == "backend"
    # Each mark is stripped on its own, not just in combination.
    for mark in marks:
        assert normalizer.normalize("Back" + mark + "end") == "backend", repr(mark)
    # A zero-width mark inside a word must not split it into two tokens.
    assert normalizer.tokens("Back\u200dend") == ["backend"]


def test_normalize_folds_case_and_width() -> None:
    normalizer = TextNormalizer()
    assert normalizer.normalize("ＡＣＭＥ Corp") == normalizer.normalize("acme corp")
    assert normalizer.normalize("STRASSE") == normalizer.normalize("strasse")


def test_normalize_empty_and_punctuation_only() -> None:
    normalizer = TextNormalizer()
    assert normalizer.normalize("") == ""
    assert normalizer.normalize("   ") == ""
    assert normalizer.normalize("!!! ??? ---") == ""


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Acme, Inc.", "acme"),
        ("ACME INC", "acme"),
        ("Acme Inc. Ltd", "acme"),
        ("Acme Technologies", "acme"),
        ("The Acme Group", "theacme"),
        ("  acme  ", "acme"),
    ],
)
def test_normalize_company_drops_suffixes(raw: str, expected: str) -> None:
    assert TextNormalizer().normalize_company(raw) == expected


def test_normalize_company_collapses_forms_but_keeps_distinct_holders() -> None:
    normalizer = TextNormalizer()
    # Corporate suffixes are noise for dedup, so they must not split a company.
    assert normalizer.normalize_company("Acme") == normalizer.normalize_company(
        "Acme Corp"
    )
    # Genuinely different employers stay different.
    assert normalizer.normalize_company("Globex") != normalizer.normalize_company(
        "Globexal"
    )
    assert normalizer.normalize_company("Acme") != normalizer.normalize_company(
        "Globex"
    )


def test_tokens_preserve_order_and_dedupe() -> None:
    assert TextNormalizer().tokens("Python Python API api") == ["python", "api"]


def test_tokens_can_drop_stopwords() -> None:
    assert TextNormalizer(remove_stopwords=True).tokens(
        "the best engineer in the world"
    ) == [
        "best",
        "engineer",
        "world",
    ]


def test_similarity_key_ignores_missing_parts() -> None:
    normalizer = TextNormalizer()
    assert normalizer.similarity_key(
        "Acme", None, "Engineer"
    ) == normalizer.similarity_key("acme", "  ", "engineer")


def test_stable_hash_separates_parts() -> None:
    # Without NUL separation these would collide.
    assert stable_hash("ab", "c") != stable_hash("a", "bc")


def test_stable_hash_is_deterministic_and_bounded() -> None:
    assert stable_hash("x", "y") == stable_hash("x", "y")
    assert len(stable_hash("x", "y", length=40)) == 40
    assert len(stable_hash("x", "y", length=16)) == 16


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Senior Software Engineer", Seniority.SENIOR),
        ("Sr. Backend Engineer", Seniority.SENIOR),
        ("Staff Engineer", Seniority.STAFF),
        ("Principal Engineer", Seniority.PRINCIPAL),
        ("Lead Engineer", Seniority.LEAD),
        ("Junior Developer", Seniority.JUNIOR),
        ("Engineering Intern", Seniority.INTERN),
        ("Head of Platform", Seniority.DIRECTOR),
        ("Chief Technology Officer", Seniority.EXECUTIVE),
        ("Software Engineer", Seniority.UNKNOWN),
        ("", Seniority.UNKNOWN),
    ],
)
def test_detect_seniority(text: str, expected: Seniority) -> None:
    assert TextNormalizer().detect_seniority(text) is expected


def test_seniority_ordering_and_unknown_floor() -> None:
    assert Seniority.SENIOR.at_least(Seniority.MID)
    assert not Seniority.MID.at_least(Seniority.SENIOR)
    # An unclassified posting must not pass a seniority floor on a guess.
    assert not Seniority.UNKNOWN.at_least(Seniority.ENTRY)
    assert not Seniority.ENTRY.at_least(Seniority.UNKNOWN)


def test_job_status_values_are_stable_strings() -> None:
    assert JobStatus.DISCOVERED == "DISCOVERED"
