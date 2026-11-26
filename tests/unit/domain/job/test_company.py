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

#: A token that names an employer rather than a category. It is not in
#: any token list, so every generated name carries the brand token the
#: stripping rule requires.
_BRAND = "Zyxwv"

#: Category words, i.e. every word that cannot be the distinctive half
#: of a key on its own (`_GENERIC_HEAD_WORDS` in the module).
_HEAD_WORDS = (
    "Data",
    "Tech",
    "Digital",
    "Cloud",
    "Cyber",
    "AI",
    "Analytics",
    "Insights",
    "Systems",
    "Media",
    "Global",
    "IT",
    "Network",
    "Security",
)

#: Business descriptors, i.e. every word that is only dropped from a
#: name that already names an employer (`_DESCRIPTOR_TOKENS`).
_DESCRIPTORS = (
    "Technologies",
    "Enterprises",
    "Industries",
    "Consulting",
    "Solutions",
    "Services",
    "Ventures",
    "Partners",
    "Capital",
    "Holdings",
    "Software",
    "Group",
    "Labs",
)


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


def test_a_generically_named_company_is_not_merged_into_its_head_word() -> None:
    """A descriptor is often the distinctive half of a name (spec §9).

    Stripping every trailing business word collapsed "Data Services",
    "Data Group" and "Data" onto one key, so three different employers
    shared a fingerprint and a company-level exclude of one hit all
    three. A descriptor is only dropped when a real name token remains.
    """
    assert company_key("Data Services") != company_key("Data Group")
    assert company_key("Data Services") != company_key("Data")
    assert company_key("Data Group") != company_key("Data")
    assert company_key("Tech Solutions") != company_key("Tech Group")
    assert company_key("Data Services") != company_key("Data Science")


def test_a_generic_name_keeps_a_key_that_is_not_a_bare_generic_word() -> None:
    """The key is never reduced to one generic word on its own."""
    for name in ("Data Services", "Data Group", "Tech Solutions", "Services Group"):
        key = company_key(name)
        assert key != ""
        assert key != name.split()[-1].lower(), name
        assert key != name.split()[0].lower(), name


def test_a_legal_form_still_drops_from_a_generic_name() -> None:
    """ "Data Services Inc" and "Data Services" are one employer."""
    assert company_key("Data Services Inc") == company_key("Data Services")
    assert company_key("Data Services LLC") == company_key("Data Services")
    assert company_key("Data") == company_key("Data Inc")


def test_a_real_name_still_strips_its_business_words() -> None:
    """ "Acme Services" and "Acme" are one employer, as they always were."""
    assert company_key("Acme Services") == company_key("Acme")
    assert company_key("Acme Solutions") == company_key("Acme")
    assert company_key("Acme Group") == company_key("Acme")
    assert company_key("Acme Technologies Holdings") == company_key("Acme")
    assert company_key("Data Services") != company_key("Acme Services")


@pytest.mark.parametrize("head", _HEAD_WORDS)
@pytest.mark.parametrize("descriptor", _DESCRIPTORS)
def test_a_generic_name_keeps_every_word(head: str, descriptor: str) -> None:
    """A name with no brand token keeps all of its words (spec §9).

    Nothing may be stripped from a name that names a category rather
    than an employer, and the key may not be reduced to its head word.
    This is the negative half of
    `test_suffix_stripping_is_stable_property`: without it, every pair
    in this table collapsed onto `head.lower()` and a company-level
    exclude of one hit all of them.
    """
    key = company_key(f"{head} {descriptor}")
    assert key != ""
    assert key == f"{head.lower()}{descriptor.lower()}"
    assert key != head.lower()
    assert key != descriptor.lower()
    # The whole name, not just the head, is what survives the projection.
    assert company_key(f"{head} {descriptor} Inc") == key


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
        alphabet=st.characters(blacklist_categories=("Cs", "Mn")),
        min_size=1,
        max_size=30,
    ),
    suffix=st.sampled_from(
        ["Inc", "LLC", "Ltd", "GmbH", "S.A.", "PLC", "Technologies", "Holdings"]
    ),
)
@hyp_settings(max_examples=200, deadline=None)
def test_suffix_stripping_is_stable_property(name: str, suffix: str) -> None:
    """A name with a suffix always reduces to the bare name's key.

    The "bare name" carries a brand token, because that is the
    precondition of the law since `company_key` stopped over-stripping
    (`_BRAND`): a corporate token must survive below a business
    descriptor before the descriptor is dropped. The unconditional
    form of this property was the over-merge itself - it asserted that
    "Data Services" and "Data" reduce to one key. The negative law, for
    names with no brand token at all, is pinned by
    `test_a_generic_name_keeps_every_word`.
    """
    bare = f"{name} {_BRAND}".strip()
    assert company_key(f"{bare} {suffix}") == company_key(bare)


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
