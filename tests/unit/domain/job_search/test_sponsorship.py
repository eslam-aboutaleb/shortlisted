"""Per-posting sponsorship signals (plan 29).

The analysis is deterministic phrase matching, so what these tests pin
is the discrimination rather than the plumbing: an offer is not a
refusal, a refusal is not silence, and silence is not an offer.

Two boundaries carry most of the weight. ``"will not sponsor"`` must be
a refusal, because the negation is attached to the verb an offer phrase
claims — and ``"no sponsorship available"`` must be a refusal even
though "sponsorship available" is an offer phrase, which is why refusal
is decided first.
"""

from __future__ import annotations

import pytest

from app.domain.common.ids import JobId
from app.domain.job.job import Job
from app.domain.job_search.preferences import SponsorshipPolicy
from app.domain.job_search.sponsorship import (
    SPONSORSHIP_OFFER_PHRASES,
    SPONSORSHIP_POLICY_LABELS,
    SPONSORSHIP_REFUSAL_PHRASES,
    SPONSORSHIP_TIER_LABELS,
    SponsorshipSignal,
    SponsorshipTier,
    analyze_sponsorship,
    signal_labels,
)

pytestmark = pytest.mark.unit


def _job(
    description: str = "",
    requirements: tuple[str, ...] = (),
    **overrides: object,
) -> Job:
    fields: dict[str, object] = {
        "id": JobId("job-1"),
        "source": "greenhouse",
        "source_job_id": "ext-1",
        "title": "Senior AI Engineer",
        "company": "Acme",
        "company_normalized": "acme",
        "description": description,
        "requirements": requirements,
    }
    fields.update(overrides)
    return Job(**fields)  # type: ignore[arg-type]


class TestTiers:
    def test_an_explicit_offer_is_an_offer(self) -> None:
        signal = analyze_sponsorship(_job("We offer visa sponsorship for this role."))
        assert signal.tier is SponsorshipTier.OFFER
        assert signal.phrase in SPONSORSHIP_OFFER_PHRASES
        assert signal.is_explicit_offer
        assert not signal.is_explicit_refusal

    def test_an_explicit_refusal_is_a_refusal(self) -> None:
        signal = analyze_sponsorship(_job("This role does not offer visa sponsorship."))
        assert signal.tier is SponsorshipTier.REFUSAL
        assert signal.phrase in SPONSORSHIP_REFUSAL_PHRASES
        assert signal.is_explicit_refusal

    def test_a_posting_that_says_nothing_is_silent(self) -> None:
        signal = analyze_sponsorship(_job("Build the AI platform. Ship it."))
        assert signal.tier is SponsorshipTier.SILENCE
        assert signal.is_silent
        assert signal.phrase is None

    def test_an_empty_posting_is_silent(self) -> None:
        assert analyze_sponsorship(_job()).tier is SponsorshipTier.SILENCE

    @pytest.mark.parametrize(
        "text",
        [
            "Visa sponsorship available",
            "We will sponsor your visa",
            "Sponsorship is provided",
            "Relocation sponsorship included",
            "H-1B sponsorship offered",
        ],
    )
    def test_offer_phrases_are_offers(self, text: str) -> None:
        assert analyze_sponsorship(_job(text)).tier is SponsorshipTier.OFFER

    @pytest.mark.parametrize(
        "text",
        [
            "No sponsorship",
            "We cannot sponsor a visa for this role",
            "Unable to provide sponsorship",
            "Candidates must be authorized to work",
            "No H-1B",
            "Sponsorship is not available for this position",
        ],
    )
    def test_refusal_phrases_are_refusals(self, text: str) -> None:
        assert analyze_sponsorship(_job(text)).tier is SponsorshipTier.REFUSAL

    def test_the_tier_vocabulary_is_closed(self) -> None:
        assert {tier.value for tier in SponsorshipTier} == {
            "offer",
            "refusal",
            "silence",
        }
        assert set(SPONSORSHIP_TIER_LABELS) == {"offer", "refusal", "silence"}


class TestPhraseBoundaries:
    def test_will_not_sponsor_is_a_refusal_not_an_offer(self) -> None:
        # The plan's own boundary: the negation belongs to the verb the
        # offer phrase claims, so the posting refuses.
        signal = analyze_sponsorship(_job("We will not sponsor a work visa."))
        assert signal.tier is SponsorshipTier.REFUSAL
        assert signal.phrase == "not sponsor"

    def test_a_refusal_beats_an_offer_phrase_nested_inside_it(self) -> None:
        # "sponsorship available" is an offer phrase; here it is the tail
        # of a refusal, and refusal is decided first.
        signal = analyze_sponsorship(_job("No sponsorship available for this role."))
        assert signal.tier is SponsorshipTier.REFUSAL
        assert signal.phrase == "no sponsorship"

    @pytest.mark.parametrize(
        "text",
        [
            "We cannot sponsor",  # word boundaries keep `not` inside `cannot`
            "We can not sponsor",  # ... and this one spells it out
            "We are unable to sponsor",  # a refusal the offer phrase `able to sponsor` covers
            "We are not able to sponsor",
            "We are not sponsoring visas",
        ],
    )
    def test_negated_sponsorship_is_a_refusal(self, text: str) -> None:
        assert analyze_sponsorship(_job(text)).tier is SponsorshipTier.REFUSAL

    def test_a_phrase_does_not_match_inside_a_longer_word(self) -> None:
        # "sponsored" is not a phrase, and word boundaries keep the
        # vocabulary from firing on a word it never claimed.
        assert analyze_sponsorship(_job("We run sponsored social clubs.")).tier is (
            SponsorshipTier.SILENCE
        )

    def test_a_plural_phrase_still_matches(self) -> None:
        signal = analyze_sponsorship(_job("Visa sponsorships are available."))
        assert signal.tier is SponsorshipTier.OFFER
        assert signal.phrase == "visa sponsorship"

    def test_matching_survives_case_and_line_breaks(self) -> None:
        # A posting's requirements arrive one per line, and the corpus is
        # whitespace-collapsed before a phrase is looked for.
        job = _job(
            "VISA\n SPONSORSHIP   is available.",
            requirements=("You will need a work permit.",),
        )
        assert analyze_sponsorship(job).tier is SponsorshipTier.OFFER


class TestPrecedence:
    """A posting that says both things is a refusal, by design."""

    def test_a_conflicting_posting_reads_as_a_refusal(self) -> None:
        job = _job(
            "Visa sponsorship is available for this role, "
            "but we will not sponsor a second relocation."
        )
        assert analyze_sponsorship(job).tier is SponsorshipTier.REFUSAL

    def test_a_realistic_offer_reads_as_an_offer(self) -> None:
        job = _job(
            "We are a remote-first team. Visa sponsorship is available for this "
            "position and we will sponsor your relocation.",
            requirements=("5+ years of Python", "Work permit assistance offered"),
        )
        assert analyze_sponsorship(job).tier is SponsorshipTier.OFFER

    def test_a_realistic_refusal_reads_as_a_refusal(self) -> None:
        job = _job(
            "Remote-first team building the AI platform.",
            requirements=(
                "You must be authorized to work in the country without sponsorship",
                "5+ years of Python",
            ),
        )
        signal = analyze_sponsorship(job)
        assert signal.tier is SponsorshipTier.REFUSAL
        assert signal.phrase == "without sponsorship"


class TestCorpus:
    def test_the_requirement_lines_are_read(self) -> None:
        job = _job(
            "Build the AI platform.", requirements=("Visa sponsorship available",)
        )
        assert analyze_sponsorship(job).tier is SponsorshipTier.OFFER

    def test_the_title_is_not_part_of_the_corpus(self) -> None:
        # The plan's corpus is the description plus the requirement lines:
        # a title that mentions sponsorship says nothing about eligibility.
        job = _job("Build the AI platform.", title="Visa Sponsorship Coordinator")
        assert analyze_sponsorship(job).tier is SponsorshipTier.SILENCE

    def test_a_refusal_in_the_requirements_overrides_an_offer_in_the_description(
        self,
    ) -> None:
        job = _job(
            "Visa sponsorship is available.",
            requirements=("You must be authorized to work without sponsorship.",),
        )
        assert analyze_sponsorship(job).tier is SponsorshipTier.REFUSAL


class TestDeterminism:
    def test_the_same_posting_reads_the_same_way(self) -> None:
        job = _job("We will sponsor the right candidate.")
        first = analyze_sponsorship(job)
        assert analyze_sponsorship(job) == first
        assert analyze_sponsorship(_job(job.description)) == first

    def test_the_signal_reports_the_phrase_that_decided_it(self) -> None:
        signal = analyze_sponsorship(_job("We cannot sponsor this role."))
        assert signal.phrase == "cannot sponsor"
        assert SponsorshipSignal(SponsorshipTier.REFUSAL, "cannot sponsor") == signal

    def test_the_phrase_vocabularies_are_frozen_lowercase_and_unique(self) -> None:
        for name, phrases in (
            ("offers", SPONSORSHIP_OFFER_PHRASES),
            ("refusals", SPONSORSHIP_REFUSAL_PHRASES),
        ):
            assert isinstance(phrases, tuple), name
            assert all(phrase == phrase.lower() for phrase in phrases), name
            assert all(phrase.strip() for phrase in phrases), name
            assert len(set(phrases)) == len(phrases), name


class TestMetricLabels:
    def test_every_label_pair_is_drawn_from_the_closed_vocabularies(self) -> None:
        for tier in SponsorshipTier:
            for policy in SponsorshipPolicy:
                labels = signal_labels(
                    SponsorshipSignal(tier, "visa sponsorship"), policy
                )
                assert labels["tier"] in SPONSORSHIP_TIER_LABELS
                assert labels["policy"] in SPONSORSHIP_POLICY_LABELS

    def test_the_policy_vocabulary_is_the_policy_enum(self) -> None:
        assert set(SPONSORSHIP_POLICY_LABELS) == {
            policy.value for policy in SponsorshipPolicy
        }
        assert SPONSORSHIP_POLICY_LABELS == ("ignore", "require", "prefer")

    def test_a_silent_posting_labels_its_tier(self) -> None:
        labels = signal_labels(
            SponsorshipSignal(SponsorshipTier.SILENCE), SponsorshipPolicy.IGNORE
        )
        assert labels == {"tier": "silence", "policy": "ignore"}
