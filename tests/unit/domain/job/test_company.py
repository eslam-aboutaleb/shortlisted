"""Company normalisation (spec §9): suffix stripping, folding, registry.

The property the dedup path needs: two spellings of one employer
must always produce one key, and two different employers must never
produce the same key. The registry decides how far a match reaches:
a subsidiary is only the same employer as its parent when the
`subsidiary` mode says so.
"""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import settings as hyp_settings
from hypothesis import strategies as st

from app.domain.job.company import (
    CompanyNormalizer,
    CompanyRegistry,
    MatchMode,
    company_key,
)

pytestmark = pytest.mark.unit

SUFFIX_VARIANTS = [
    "Acme Inc",
    "ACME INC.",
    "acme inc",
    "Acme, Inc.",
    "Acme LLC",
    "ACME  INC",
    "  Acme Inc  ",
]

SUFFIX_CASES = [
    ("Google LLC", "Google"),
    ("Acme, Inc.", "Acme"),
    ("Acme Inc. Ltd.", "Acme"),
    ("café GmbH", "Cafe"),
    ("STRASSE Technologies Holdings", "Strasse"),
    ("Acme S.A.", "Acme"),
    ("Acme PLC", "Acme"),
    ("Acme   Technologies   Holdings", "Acme"),
    ("Acme\tHoldings", "Acme"),
    ("Acme Corp.", "Acme"),
    ("Acme Corporation", "Acme"),
    ("Acme Co.", "Acme"),
    ("Acme Company", "Acme"),
    ("Acme Group", "Acme"),
    ("Acme Labs", "Acme"),
    ("Acme Software", "Acme"),
    ("Acme Solutions", "Acme"),
    ("Acme Services", "Acme"),
    ("Acme Limited", "Acme"),
    ("Acme Ltd.", "Acme"),
    ("Acme Ventures", "Acme"),
    ("Acme Consulting", "Acme"),
    ("Acme Partners", "Acme"),
    ("Acme Industries", "Acme"),
    ("Acme Capital", "Acme"),
    ("Acme Enterprises", "Acme"),
    ("Acme Pty Ltd", "Acme"),
    ("Acme Sdn Bhd", "Acme"),
    ("Acme de CV", "Acme"),
    ("Acme S. de R.L.", "Acme"),
    ("Acme SARL", "Acme"),
    ("Acme Srl", "Acme"),
    ("Acme S.p.A.", "Acme"),
    ("Acme BV", "Acme"),
    ("Acme NV", "Acme"),
    ("Acme AG", "Acme"),
    ("Acme AB", "Acme"),
    ("Acme Oy", "Acme"),
    ("Acme Oyj", "Acme"),
    ("Acme ASA", "Acme"),
    ("Acme JSC", "Acme"),
    ("Acme Bhd", "Acme"),
    ("Acme TBK", "Acme"),
    ("Acme PT", "Acme"),
    ("Acme KG", "Acme"),
    ("Acme SE", "Acme"),
    ("Acme SC", "Acme"),
    ("Acme SL", "Acme"),
    ("Acme SLU", "Acme"),
    ("Acme SRO", "Acme"),
    ("Acme Kft", "Acme"),
    ("Acme Doo", "Acme"),
    ("Acme EURL", "Acme"),
    ("Acme SAS", "Acme"),
    ("Acme SASU", "Acme"),
]


@pytest.mark.parametrize(("variant", "expected"), SUFFIX_CASES)
def test_legal_suffixes_are_stripped(variant: str, expected: str) -> None:
    assert company_key(variant) == company_key(expected)


def test_suffix_variants_collapse_to_one_key() -> None:
    keys = {company_key(variant) for variant in SUFFIX_VARIANTS}
    assert keys == {company_key("Acme")}


def test_diacritics_are_folded() -> None:
    assert company_key("Café GmbH") == company_key("Cafe GmbH")
    assert company_key("STRASSE") == company_key("straße")
    assert company_key("Àccénté Inc") == company_key("Accente")


def test_whitespace_and_case_are_normalised() -> None:
    assert company_key("Acme   Inc") == company_key("acme inc")
    assert company_key("Acme\tInc") == company_key("Acme Inc")
    assert company_key("  Acme  ") == company_key("Acme")


def test_empty_and_punctuation_only_names() -> None:
    assert company_key("") == ""
    assert company_key("   ") == ""
    assert company_key("...") == ""


def test_distinct_companies_keep_distinct_keys() -> None:
    assert company_key("Acme") != company_key("Acme Widgets")
    assert company_key("Acme") != company_key("Acme Widgets Ltd")
    assert company_key("Apple") != company_key("Apple Store")


def test_normalize_is_idempotent() -> None:
    normalizer = CompanyNormalizer()
    once = normalizer.normalize("Acme, Inc.")
    assert normalizer.normalize(once) == once


@given(st.text(min_size=0, max_size=40))
@hyp_settings(max_examples=200, deadline=None)
def test_company_key_is_idempotent_property(name: str) -> None:
    once = company_key(name)
    assert company_key(once) == once


@given(
    name=st.text(
        alphabet=st.characters(blacklist_categories=("Cs", "Mn")), min_size=1, max_size=30
    ),
    suffix=st.sampled_from(
        ["Inc", "LLC", "Ltd", "GmbH", "S.A.", "PLC", "Technologies", "Holdings"]
    ),
)
@hyp_settings(max_examples=200, deadline=None)
def test_suffix_stripping_is_stable_property(name: str, suffix: str) -> None:
    """A name with a suffix always reduces to the bare name's key."""
    with_suffix = f"{name} {suffix}"
    assert company_key(with_suffix) == company_key(name)


def test_exact_mode_requires_identical_strings() -> None:
    registry = CompanyRegistry()
    assert registry.matches("Google LLC", "Google LLC", mode=MatchMode.EXACT)
    assert not registry.matches("Google LLC", "Google", mode=MatchMode.EXACT)
    assert not registry.matches("google llc", "Google LLC", mode=MatchMode.EXACT)


def test_normalized_mode_ignores_suffixes() -> None:
    registry = CompanyRegistry()
    assert registry.matches("Google LLC", "Google", mode=MatchMode.NORMALIZED)
    assert registry.matches("google", "GOOGLE INC.", mode=MatchMode.NORMALIZED)
    assert not registry.matches("Google", "Alphabet", mode=MatchMode.NORMALIZED)


def test_parent_mode_matches_the_parent_company() -> None:
    registry = CompanyRegistry()
    registry.add_parent("Alphabet", "Google")
    assert registry.matches("Alphabet", "Google", mode=MatchMode.PARENT)
    assert registry.matches("Google", "Google", mode=MatchMode.PARENT)
    assert not registry.matches("Alphabet", "Google", mode=MatchMode.NORMALIZED)


def test_subsidiary_is_matched_only_in_subsidiary_mode() -> None:
    registry = CompanyRegistry()
    registry.add_subsidiary("Google", "YouTube")
    assert registry.matches("YouTube", "Google", mode=MatchMode.SUBSIDIARY)
    assert not registry.matches("YouTube", "Google", mode=MatchMode.PARENT)
    assert not registry.matches("YouTube", "Google", mode=MatchMode.NORMALIZED)
    assert not registry.matches("YouTube", "Google", mode=MatchMode.EXACT)


def test_subsidiary_mode_is_transitive() -> None:
    registry = CompanyRegistry()
    registry.add_subsidiary("Alphabet", "Google")
    registry.add_subsidiary("Google", "YouTube")
    assert registry.matches("YouTube", "Alphabet", mode=MatchMode.SUBSIDIARY)
    assert registry.matches("DeepMind", "Alphabet", mode=MatchMode.SUBSIDIARY) is False


def test_parent_mode_walks_the_whole_chain() -> None:
    registry = CompanyRegistry()
    registry.add_parent("Alphabet", "Google")
    registry.add_parent("Google", "YouTube")
    assert registry.matches("Alphabet", "YouTube", mode=MatchMode.PARENT)


def test_alias_resolution_in_normalized_mode() -> None:
    registry = CompanyRegistry()
    registry.add_alias("YT", "Google")
    assert registry.matches("YT", "Google", mode=MatchMode.NORMALIZED)
    assert registry.matches("YT", "Google LLC", mode=MatchMode.NORMALIZED)
    assert not registry.matches("YT", "Google", mode=MatchMode.EXACT)


def test_registry_entries_are_user_editable() -> None:
    registry = CompanyRegistry()
    registry.add_subsidiary("Google", "YouTube")
    assert registry.matches("YouTube", "Google", mode=MatchMode.SUBSIDIARY)
    registry.add_parent("Alphabet", "Google")
    assert registry.matches("Alphabet", "Google", mode=MatchMode.PARENT)


def test_registry_accepts_initial_entries() -> None:
    registry = CompanyRegistry(
        [
            ("alias", "YT", "Google"),
            ("parent", "Alphabet", "Google"),
            ("subsidiary", "Google", "YouTube"),
        ]
    )
    assert registry.matches("YT", "Google", mode=MatchMode.NORMALIZED)
    assert registry.matches("Alphabet", "Google", mode=MatchMode.PARENT)
    assert registry.matches("YouTube", "Google", mode=MatchMode.SUBSIDIARY)


def test_normalizer_delegates_to_the_registry() -> None:
    registry = CompanyRegistry()
    registry.add_subsidiary("Google", "YouTube")
    normalizer = CompanyNormalizer(registry=registry)
    assert normalizer.normalize("Google LLC") == company_key("Google")
    assert normalizer.matches("YouTube", "Google", mode=MatchMode.SUBSIDIARY)
    assert not normalizer.matches("YouTube", "Google", mode=MatchMode.NORMALIZED)


def test_normalizer_default_registry_is_empty() -> None:
    normalizer = CompanyNormalizer()
    assert normalizer.normalize("Acme Inc") == company_key("Acme")
    assert not normalizer.matches("Acme", "Acme Widgets", mode=MatchMode.NORMALIZED)


def test_match_mode_values() -> None:
    assert {mode.value for mode in MatchMode} == {
        "exact",
        "normalized",
        "parent",
        "subsidiary",
    }


def test_cyclic_parent_links_do_not_loop() -> None:
    registry = CompanyRegistry()
    registry.add_parent("A", "B")
    registry.add_parent("B", "A")
    assert registry.matches("A", "B", mode=MatchMode.PARENT)


def test_self_reference_does_not_loop() -> None:
    registry = CompanyRegistry()
    registry.add_parent("Acme", "Acme")
    assert registry.matches("Acme", "Acme", mode=MatchMode.PARENT)
