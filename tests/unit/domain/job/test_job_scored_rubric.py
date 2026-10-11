"""The `job.scored` payload and the rubric it now carries.

The rubric is additive: a subscriber that never heard of
`dimension_scores` must keep working, and a payload built before the
rubric existed must keep validating. These tests pin both halves of
that — that the rubric is *there* when the hook reported one, in a
bounded shape with no free text, and that an event built without one
is exactly the payload it always was.

A third property is enforced here rather than trusted: the rubric
travelling on the wire is projected through `DimensionScore`, so a
dimension outside the five the rubric names raises instead of
reaching a stream as if it were an analysis.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, JobId
from app.domain.job.events import JOB_SCORED, job_scored
from app.domain.job.job import Job
from app.domain.matching.fit_score import (
    DIMENSION_COMPENSATION,
    DIMENSION_CV_MATCH,
    EVIDENCE_PARTIAL,
    EVIDENCE_SUPPORTED,
    EVIDENCE_UNKNOWN,
    SCORING_DIMENSIONS,
    DimensionScore,
)

pytestmark = pytest.mark.unit

CANDIDATE = CandidateId("candidate-1")
NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)


def _job() -> Job:
    return Job(
        id=JobId("job-1"),
        source="test",
        source_job_id="ext-1",
        title="Backend Engineer",
        company="Acme",
        company_normalized="acme",
        description="Build Python services.",
        fingerprint="fp-1",
    )


def _rubric() -> tuple[DimensionScore, ...]:
    """The five dimensions, each with the evidence and gaps it cites.

    Deliberately carrying evidence and gaps: the wire projection has
    to drop them, and a rubric without them could not show that.
    """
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


def _expected(rubric: tuple[DimensionScore, ...]) -> tuple[dict[str, Any], ...]:
    """The bounded projection of a rubric: name, score, tier, nothing else.

    A tuple, exactly as `job_filtered` carries its reasons: the payload
    is handed to in-process subscribers and JSON to a real bus, and a
    tuple serializes to the same array either way.
    """
    return tuple(
        {
            "dimension": dimension.dimension,
            "score": dimension.score,
            "evidence_tier": dimension.evidence_tier,
        }
        for dimension in rubric
    )


def _scored(**overrides: Any) -> Any:
    fields: dict[str, Any] = {
        "occurred_at": NOW,
        "candidate_id": CANDIDATE,
        "job": _job(),
        "score": 78,
    }
    fields.update(overrides)
    return job_scored(**fields)


# ---------------------------------------------------------------------------
# The rubric, on the wire
# ---------------------------------------------------------------------------


def test_the_scored_event_carries_the_five_dimensions_with_their_tiers() -> None:
    rubric = _rubric()

    event = _scored(dimension_scores=rubric)

    assert event.name == JOB_SCORED
    assert event.payload["dimension_scores"] == _expected(rubric)
    assert {entry["dimension"] for entry in event.payload["dimension_scores"]} == set(
        SCORING_DIMENSIONS
    )


def test_the_carried_rubric_is_bounded_to_names_tiers_and_scores() -> None:
    event = _scored(dimension_scores=_rubric())

    assert set(event.payload) == {"job_id", "score", "dimension_scores"}
    for entry in event.payload["dimension_scores"]:
        # No free text rides on the event: neither the citations, which
        # name career facts and quote the posting, nor the gaps, which
        # are prose. The event is read at a glance; the match stores it.
        assert set(entry) == {"dimension", "score", "evidence_tier"}


def test_a_rubric_reported_as_mappings_is_projected_the_same_way() -> None:
    """What a hook reports is `FitScore.to_dict()`, not value objects."""

    event = _scored(dimension_scores=[dimension.to_dict() for dimension in _rubric()])

    assert event.payload["dimension_scores"] == _expected(_rubric())


def test_the_rubric_survives_the_json_round_trip_a_bus_puts_it_through() -> None:
    event = _scored(dimension_scores=_rubric())
    restored = json.loads(json.dumps(event.to_dict()))

    assert restored["payload"]["dimension_scores"] == list(_expected(_rubric()))


# ---------------------------------------------------------------------------
# Additive: nothing else about the payload changes
# ---------------------------------------------------------------------------


def test_an_event_with_no_rubric_is_exactly_the_payload_it_always_was() -> None:
    event = _scored()

    assert event.payload == {"job_id": str(_job().id), "score": 78}
    assert "dimension_scores" not in event.payload


def test_an_empty_rubric_is_not_a_rubric() -> None:
    event = _scored(dimension_scores=[])

    assert event.payload == {"job_id": str(_job().id), "score": 78}


def test_the_old_payload_still_validates_against_the_new_event() -> None:
    """A payload written before the rubric existed reads as valid now.

    The consumer's read is a `payload.get(...)`: a key that is not
    there is an analysis that did not report one, not a malformed
    event. The event also survives the JSON round trip a real bus
    puts every payload through.
    """
    event = _scored()
    restored = json.loads(json.dumps(event.to_dict()))

    assert restored["payload"].get("dimension_scores", ()) == ()
    assert restored["payload"]["score"] == 78
    assert restored["name"] == JOB_SCORED


# ---------------------------------------------------------------------------
# The rubric is the closed set, or nothing
# ---------------------------------------------------------------------------


def test_a_dimension_the_rubric_does_not_name_raises_rather_than_travelling() -> None:
    fabricated = DimensionScore(
        dimension=DIMENSION_CV_MATCH,
        score=4,
        evidence_tier=EVIDENCE_SUPPORTED,
    ).to_dict()
    fabricated["dimension"] = "salary"

    with pytest.raises(PermanentError):
        _scored(dimension_scores=[fabricated])


def test_a_dimension_scored_outside_the_rubric_bounds_raises() -> None:
    fabricated = DimensionScore(
        dimension=DIMENSION_COMPENSATION,
        score=2,
        evidence_tier=EVIDENCE_SUPPORTED,
    ).to_dict()
    fabricated["score"] = 9

    with pytest.raises(PermanentError):
        _scored(dimension_scores=[fabricated])
