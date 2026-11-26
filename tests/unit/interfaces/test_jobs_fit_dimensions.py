"""The rubric on the jobs API response.

The response model is the review screen's contract, and the projection
that fills it is the only place a stored rubric becomes a payload. These
tests pin the three statements the response makes — that a stored rubric
is served as the analysis reported it, that an analysis which carried
none returns an empty list rather than five invented dimensions, and
that an entry which is not one of the five the rubric names is dropped
rather than served — without a database, because none of it is a
database concern.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from app.domain.common.ids import CandidateId, JobId
from app.domain.common.text_norm import JobStatus, Seniority
from app.domain.matching.fit_score import (
    EVIDENCE_PARTIAL,
    EVIDENCE_SUPPORTED,
    EVIDENCE_UNKNOWN,
    SCORING_DIMENSIONS,
    DimensionScore,
)
from app.domain.matching.ports import JobMatchRecord
from app.domain.ports import JobRecord
from app.interfaces.api.routers.jobs import _dimensions, _job_fields
from app.interfaces.api.schemas.jobs import JobDetail, JobSummary

pytestmark = pytest.mark.unit

CANDIDATE = CandidateId("candidate-1")
JOB_ID = JobId("3f2a1b0c-0000-4000-8000-000000000001")
NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


def _rubric() -> tuple[DimensionScore, ...]:
    tiers = (EVIDENCE_SUPPORTED, EVIDENCE_PARTIAL, EVIDENCE_UNKNOWN)
    return tuple(
        DimensionScore(
            dimension=dimension,
            score=1 + index,
            evidence_tier=tiers[index % 3],
            evidence=(f"fact-{index}",),
            gaps=(f"check {dimension}",),
        )
        for index, dimension in enumerate(sorted(SCORING_DIMENSIONS))
    )


def _match(**overrides: Any) -> JobMatchRecord:
    fields: dict[str, Any] = {
        "candidate_id": CANDIDATE,
        "job_id": JOB_ID,
        "score": 74,
        "weighted_score": 0.81,
        "components": {
            "hard_failures": [],
            "required_match": 0.75,
            "preferred_match": 0.5,
            "reasons": ["the fit analysis scored it 74"],
            "breakdown": {"semantic_fit": 0.74},
            "exploration_boost": 0.0,
            "dimension_scores": [d.to_dict() for d in _rubric()],
        },
        "strengths": ("Python in production",),
        "gaps": ("No Kubernetes evidence",),
        "scored_at": NOW,
    }
    fields.update(overrides)
    return JobMatchRecord(**fields)


def _record() -> JobRecord:
    return JobRecord(
        id=JOB_ID,
        candidate_id=CANDIDATE,
        fingerprint="fp-1",
        source="greenhouse",
        external_id="ext-1",
        url="https://boards.example.test/jobs/1",
        title="Backend Engineer",
        company="Example Labs",
        company_normalized="example labs",
        discovered_at=NOW,
        status=JobStatus.SCORED,
        seniority=Seniority.MID,
    )


def test_the_detail_carries_the_rubric_as_the_analysis_reported_it() -> None:
    match = _match()

    detail = JobDetail(**_job_fields(_record(), match))

    assert detail.fit_score == 74
    carried = [
        (entry.dimension, entry.score, entry.evidence_tier)
        for entry in detail.fit_dimension_scores
    ]
    assert carried == [(d.dimension, d.score, d.evidence_tier) for d in _rubric()]
    assert detail.fit_dimension_scores[0].evidence == ["fact-0"]
    assert detail.fit_dimension_scores[0].gaps == ["check compensation"]


def test_a_match_with_no_rubric_returns_an_empty_rubric() -> None:
    """A v1 analysis carries no key, and an absent key is an absent rubric."""
    components = {
        key: value
        for key, value in _match().components.items()
        if key != "dimension_scores"
    }
    match = _match(components=components)

    detail = JobDetail(**_job_fields(_record(), match))

    assert detail.fit_dimension_scores == []
    assert detail.fit_score == 74, "an absent rubric is not an absent analysis"


def test_no_stored_analysis_returns_no_rubric() -> None:
    """No analysis means no rubric: five dimensions would be a fabrication."""
    detail = JobDetail(**_job_fields(_record(), None))

    assert detail.fit_score is None
    assert detail.fit_dimension_scores == []
    assert JobSummary(**_job_fields(_record(), None)).fit_dimension_scores == []


def test_a_dimension_the_rubric_does_not_name_is_dropped() -> None:
    """The closed set is the boundary of what may be called a dimension.

    A stored row that carries something else is not served: an entry
    the domain would refuse to construct is an entry a reviewer cannot
    trust, so it is dropped rather than rendered.
    """
    stored = _rubric()[0].to_dict()
    stored["dimension"] = "salary"
    components = dict(_match().components)
    components["dimension_scores"] = [stored]

    served = _dimensions(_match(components=components))

    assert served == []
