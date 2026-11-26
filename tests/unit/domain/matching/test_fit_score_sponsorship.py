"""The `red_flags` dimension as a posting's sponsorship reads it (plan 29).

The dimension already exists and its documented purpose already covers
eligibility gaps, so what these tests pin is how the three tiers map
onto it — and the invariant that keeps the mapping honest: a tier the
posting actually spoke about is `supported` and cites the phrase it
decided on, and silence is `unknown` with a gap instead of a score it
did not earn.
"""

from __future__ import annotations

import pytest

from app.domain.common.ids import JobId
from app.domain.job.job import Job
from app.domain.job_search.sponsorship import (
    SponsorshipSignal,
    analyze_sponsorship,
)
from app.domain.matching.fit_score import (
    CONFIDENCE_HIGH,
    CONFIDENCE_LOW,
    CONFIDENCE_MEDIUM,
    DIMENSION_COMPENSATION,
    DIMENSION_CULTURAL_SIGNALS,
    DIMENSION_CV_MATCH,
    DIMENSION_RED_FLAGS,
    DIMENSION_TARGET_ALIGNMENT,
    EVIDENCE_SUPPORTED,
    EVIDENCE_UNKNOWN,
    DimensionScore,
    FitScore,
    red_flags_dimension,
)

pytestmark = pytest.mark.unit


def _job(description: str) -> Job:
    return Job(
        id=JobId("job-1"),
        source="greenhouse",
        source_job_id="ext-1",
        title="Senior AI Engineer",
        company="Acme",
        company_normalized="acme",
        description=description,
    )


def _signal(description: str) -> SponsorshipSignal:
    return analyze_sponsorship(_job(description))


def _dimension(**overrides: object) -> DimensionScore:
    """A supported dimension, for the full-rubric confidence cases."""
    fields: dict[str, object] = {
        "dimension": DIMENSION_CV_MATCH,
        "score": 4,
        "evidence_tier": EVIDENCE_SUPPORTED,
        "evidence": ("fact-1",),
    }
    fields.update(overrides)
    return DimensionScore(**fields)  # type: ignore[arg-type]


class TestOffer:
    def test_an_offer_earns_the_clean_score_and_cites_the_phrase(self) -> None:
        signal = _signal("Visa sponsorship is available for this role.")
        dimension = red_flags_dimension(signal)
        assert dimension.dimension == DIMENSION_RED_FLAGS
        assert dimension.score == 5
        assert dimension.evidence_tier == EVIDENCE_SUPPORTED
        assert dimension.evidence == (
            'the posting offers work-authorization sponsorship: "visa sponsorship"',
        )
        assert dimension.gaps == ()


class TestRefusal:
    def test_a_refusal_earns_the_worst_score_and_opens_a_gap(self) -> None:
        signal = _signal("We will not sponsor a work visa.")
        dimension = red_flags_dimension(signal)
        assert dimension.score == 1
        assert dimension.evidence_tier == EVIDENCE_SUPPORTED
        assert dimension.evidence == (
            'the posting refuses work-authorization sponsorship: "not sponsor"',
        )
        assert dimension.gaps == (
            "the posting states it does not sponsor work authorization",
        )


class TestSilence:
    def test_silence_is_unknown_with_a_gap_and_no_evidence(self) -> None:
        dimension = red_flags_dimension(_signal("Build the AI platform."))
        assert dimension.score == 3
        assert dimension.evidence_tier == EVIDENCE_UNKNOWN
        assert dimension.evidence == ()
        assert dimension.gaps == (
            "the posting does not state whether it sponsors work authorization",
        )


class TestInvariants:
    def test_a_tier_that_matched_something_never_reads_as_unknown(self) -> None:
        for description in (
            "Visa sponsorship available",
            "We cannot sponsor this role",
        ):
            dimension = red_flags_dimension(_signal(description))
            assert dimension.evidence_tier is EVIDENCE_SUPPORTED
            assert dimension.evidence, description

    def test_the_dimension_survives_serialization(self) -> None:
        dimension = red_flags_dimension(_signal("We will not sponsor a visa."))
        assert DimensionScore.from_dict(dimension.to_dict()) == dimension


class TestScoringPath:
    def test_a_lone_sponsorship_dimension_derives_low_confidence(self) -> None:
        # Documented, not accidental: `FitScore` derives its confidence
        # from the dimensions it carries, and the four the rubric did not
        # check count as unknown. Attach this dimension to an analysis
        # that carries the full rubric.
        fit = FitScore(
            fit_score=72,
            dimension_scores=(red_flags_dimension(_signal("Nothing here")),),
        )
        assert fit.confidence == CONFIDENCE_LOW

    def test_a_full_rubric_with_silence_is_medium_not_high(self) -> None:
        fit = FitScore(
            fit_score=72,
            dimension_scores=(
                _dimension(dimension=DIMENSION_CV_MATCH),
                _dimension(dimension=DIMENSION_TARGET_ALIGNMENT),
                _dimension(dimension=DIMENSION_COMPENSATION),
                _dimension(dimension=DIMENSION_CULTURAL_SIGNALS),
                red_flags_dimension(_signal("Nothing here")),
            ),
        )
        assert fit.confidence == CONFIDENCE_MEDIUM

    def test_a_full_rubric_of_offers_is_high(self) -> None:
        fit = FitScore(
            fit_score=72,
            dimension_scores=(
                _dimension(dimension=DIMENSION_CV_MATCH),
                _dimension(dimension=DIMENSION_TARGET_ALIGNMENT),
                _dimension(dimension=DIMENSION_COMPENSATION),
                _dimension(dimension=DIMENSION_CULTURAL_SIGNALS),
                red_flags_dimension(_signal("Visa sponsorship available")),
            ),
        )
        assert fit.confidence == CONFIDENCE_HIGH

    def test_the_dimension_round_trips_inside_a_fit_score(self) -> None:
        dimension = red_flags_dimension(_signal("We are unable to sponsor this role."))
        fit = FitScore(fit_score=40, dimension_scores=(dimension,))
        assert FitScore.from_dict(fit.to_dict()) == fit
