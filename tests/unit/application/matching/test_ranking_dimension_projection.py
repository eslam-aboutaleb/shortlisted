"""The rubric in the ranking's persistence projection.

The ranking writes `job_matches.components`, and the rubric belongs
there with the rest of the `FitScore` fields that have no column: these
tests pin that a ranked posting persists its five dimensions, that they
survive the mapper a row goes through on its way to the JSONB column
and back, and that an analysis without a rubric persists an empty one
rather than a fabricated one.

Drop the `dimension_scores` key from `JobRanker._record` and the first
three go red; the fourth asserts what a row written before the
projection reads back as.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from app.application.matching.ranking import JobRanker
from app.domain.common.clock import FrozenClock, SeededRandomSource
from app.domain.common.ids import CandidateId, JobId
from app.domain.job.job import (
    EmploymentType,
    Job,
    RemoteType,
    Seniority,
)
from app.domain.job_search.preferences import SearchPreferences
from app.domain.matching.fit_score import (
    EVIDENCE_PARTIAL,
    EVIDENCE_SUPPORTED,
    EVIDENCE_UNKNOWN,
    SCORING_DIMENSIONS,
    DimensionScore,
    FitScore,
)
from app.domain.matching.ports import JobMatchRecord, JobMatchRepository
from app.infrastructure.db.models import JobMatch as JobMatchModel
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.repositories.in_memory.job_match import (
    InMemoryJobMatchRepository,
)
from app.infrastructure.db.repositories.sql.job_match import _to_model, _to_record

pytestmark = pytest.mark.unit

CANDIDATE = CandidateId("candidate-1")
#: A real UUID: `job_matches.job_id` is one, and the mapper's own
#: conversion is part of the round trip under test.
JOB_ID = JobId("3f2a1b0c-0000-4000-8000-000000000001")
NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)


def _job() -> Job:
    return Job(
        id=JOB_ID,
        source="test",
        source_job_id="ext-1",
        title="Backend Engineer",
        company="Acme",
        company_normalized="acme",
        description="Build Python services.",
        requirements=("Python required",),
        skills=("python",),
        location=("Berlin",),
        posted_at=NOW,
        seniority=Seniority.MID,
        remote_type=RemoteType.HYBRID,
        employment_type=EmploymentType.FULL_TIME,
        fingerprint="fp-1",
    )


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


def _fit(**overrides: Any) -> FitScore:
    fields: dict[str, Any] = {
        "fit_score": 72,
        "confidence": 0.9,
        "strengths": ("Python experience",),
        "gaps": (),
        "hard_failures": (),
        "required_match": 0.75,
        "preferred_match": 0.5,
        "explanations": (),
        "evidence_fact_ids": (),
        "dimension_scores": _rubric(),
    }
    fields.update(overrides)
    return FitScore(**fields)


def _ranker(store: JobMatchRepository | None = None) -> JobRanker:
    return JobRanker(
        clock=FrozenClock(NOW),
        random_source=SeededRandomSource(0),
        candidate_id=CANDIDATE,
        job_match_store=store,
    )


async def _ranked_record(**overrides: Any) -> JobMatchRecord:
    """One ranked posting, as the store holds it."""
    session = MemorySession()
    store = InMemoryJobMatchRepository(session)
    ranker = _ranker(store=store)
    job = _job()

    ranked = await ranker.rank(
        jobs=[job], fits={job.id: _fit(**overrides)}, preferences=SearchPreferences()
    )
    await session.commit()

    assert len(ranked) == 1
    record = await store.get(job_id=job.id)
    assert record is not None
    return record


async def test_the_persisted_record_carries_the_rubric_as_the_analysis_reported_it() -> (
    None
):
    record = await _ranked_record()

    stored = record.components["dimension_scores"]
    assert stored == [dimension.to_dict() for dimension in _rubric()]
    # And it reads back as the same value objects, not merely as the
    # same JSON: the citation and the gap survive with the score.
    assert [DimensionScore.from_dict(entry) for entry in stored] == list(_rubric())


async def test_the_rubric_survives_the_mapper_round_trip_a_row_goes_through() -> None:
    """Ranking output -> `JobMatchModel` -> `JobMatchRecord`, like a stored row.

    The projection is not finished when it is built: it is finished
    when the JSONB column can hold it and the read path can hand it
    back. The JSON dumps/load stands in for the column's own
    dialect, which is what a `dict[str, Any]` JSONB value goes through.
    """
    record = await _ranked_record()
    row = _to_model(record)
    assert isinstance(row, JobMatchModel)
    # The column stores and returns JSON: what comes back is a plain
    # dict the transport has rebuilt, not the dataclass's own.
    row.components = json.loads(json.dumps(row.components))

    restored = _to_record(row)

    assert restored.components == record.components
    restored_rubric = [
        DimensionScore.from_dict(entry)
        for entry in restored.components["dimension_scores"]
    ]
    assert restored_rubric == list(_rubric())
    # The rest of the projection is untouched by the round trip.
    assert restored.components["reasons"] == record.components["reasons"]
    assert restored.components["breakdown"] == record.components["breakdown"]


async def test_an_analysis_without_a_rubric_persists_an_empty_one() -> None:
    """A v1 analysis says "no rubric", which is not five invented dimensions."""
    record = await _ranked_record(dimension_scores=())

    assert record.components["dimension_scores"] == []


async def test_a_v1_record_written_before_this_projection_reads_as_empty() -> None:
    """A row written by an older build has no key at all, and that is honest."""
    legacy = JobMatchRecord(
        candidate_id=CANDIDATE,
        job_id=JobId(str(uuid.uuid4())),
        score=60,
        weighted_score=0.6,
        components={
            "hard_failures": [],
            "required_match": 0.5,
            "preferred_match": 0.5,
            "reasons": ["a legacy reason"],
            "breakdown": {"semantic_fit": 0.6},
            "exploration_boost": 0.0,
        },
        scored_at=NOW,
    )

    restored = _to_record(_to_model(legacy))

    assert restored.components.get("dimension_scores") is None
