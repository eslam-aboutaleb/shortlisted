"""The scoring task's `job.scored` payload.

The task is the other place a score is produced, so it is the other
place an operator watching the stream looks for a breakdown. Two
things are pinned here:

* a hook that reports its whole analysis — the cascade does, through
  `ScoreOutcome.details` — publishes the five dimensions with their
  tiers and scores on the event;
* a hook that reports nothing about them — a `ScoreOutcome` with no
  details, which is what every hook before the rubric looked like —
  publishes the payload it always did, so a subscriber written against
  the old shape keeps working.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest

from app.config.settings import load_settings
from app.domain.common.clock import FrozenClock, SequentialGenerator
from app.domain.common.ids import CandidateId, JobId
from app.domain.job.events import JOB_SCORED, ScoreOutcome
from app.domain.job.job import Job
from app.domain.job_search.preferences import SearchPreferences
from app.domain.matching.fit_score import (
    EVIDENCE_PARTIAL,
    EVIDENCE_SUPPORTED,
    EVIDENCE_UNKNOWN,
    SCORING_DIMENSIONS,
    DimensionScore,
)
from app.workers.checkpoints import InMemoryWorkflowRunStore

pytestmark = pytest.mark.unit

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
CANDIDATE = CandidateId("candidate-1")

LLM_MODELS: dict[str, str] = {
    "extraction": "test/extraction",
    "classification": "test/classification",
    "embeddings": "test/embeddings",
    "job_matching": "test/matching",
    "answer_generation": "test/answers",
    "validation": "test/validation",
}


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


def _analysis(**overrides: Any) -> dict[str, Any]:
    """A full fit analysis, as `FitScoringCascade.score` reports one."""
    fields: dict[str, Any] = {
        "fit_score": 72,
        "confidence": 0.9,
        "strengths": ["Python experience"],
        "gaps": [],
        "hard_failures": [],
        "required_match": 0.75,
        "preferred_match": 0.5,
        "explanations": [],
        "evidence_fact_ids": [],
        "dimension_scores": [dimension.to_dict() for dimension in _rubric()],
    }
    fields.update(overrides)
    return fields


class _Bus:
    """An event bus that keeps every event it was handed."""

    def __init__(self) -> None:
        self.published: list[Any] = []

    async def publish(self, event: Any) -> None:
        self.published.append(event)


class _Loader:
    def __init__(self, jobs: Sequence[Job]) -> None:
        self._jobs = list(jobs)

    async def postings(
        self, *, candidate_id: CandidateId, job_ids: Sequence[str] = ()
    ) -> tuple[Job, ...]:
        return tuple(self._jobs)


class _Scorer:
    """A hook reporting a whole analysis, as the cascade does."""

    def __init__(self, details: Mapping[str, Any], score: int = 78) -> None:
        self._details = dict(details)
        self._score = score

    async def score(self, job: Job, *, preferences: SearchPreferences) -> ScoreOutcome:
        return ScoreOutcome(score=self._score, details=dict(self._details))


class _SettingsStore:
    async def get(self, candidate_id: CandidateId) -> Any:
        return None


class _Repositories:
    settings = _SettingsStore()


@dataclass
class _UnitOfWork:
    """A unit of work over nothing: the task only reads preferences."""

    repositories: Any = field(default_factory=_Repositories)

    def __call__(self) -> Any:
        return self

    async def __aenter__(self) -> Any:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def commit(self) -> None:
        return None


def _deps(*, scorer: Any, bus: _Bus | None = None, loader: Any | None = None) -> Any:
    """One delivery's dependencies: a fresh run store per call, nothing else.

    The task's only database read is the candidate's preferences, so the
    unit of work answers "none stored" and the task runs on defaults.
    """
    from app.workers.scoring import ScoringDeps

    runs = InMemoryWorkflowRunStore(FrozenClock(NOW))
    return ScoringDeps(
        uow_factory=_UnitOfWork(),
        run_writer=lambda _uow: runs,
        events=bus if bus is not None else _Bus(),
        settings=load_settings(_env_file=None, llm={"models": LLM_MODELS}),
        clock=FrozenClock(NOW),
        ids=SequentialGenerator("test"),
        scorer=scorer,
        loader=loader,
    )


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


# ---------------------------------------------------------------------------
# The rubric, published
# ---------------------------------------------------------------------------


async def test_a_hook_reporting_its_analysis_publishes_the_rubric() -> None:
    from app.workers.scoring import ScoringRequest, execute

    bus = _Bus()
    deps = _deps(scorer=_Scorer(_analysis()), bus=bus, loader=_Loader([_job()]))

    await execute(ScoringRequest(candidate_id=CANDIDATE), deps, attempt=1)

    (event,) = bus.published
    assert event.name == JOB_SCORED
    assert list(event.payload["dimension_scores"]) == [
        {
            "dimension": dimension.dimension,
            "score": dimension.score,
            "evidence_tier": dimension.evidence_tier,
        }
        for dimension in _rubric()
    ]
    # No free text on the event: the citations and the gaps stay on the match.
    assert all(
        set(entry) == {"dimension", "score", "evidence_tier"}
        for entry in event.payload["dimension_scores"]
    )


async def test_a_hook_reporting_nothing_publishes_the_payload_it_always_did() -> None:
    """`ScoreOutcome` with no details is what every pre-rubric hook returned."""
    from app.workers.scoring import ScoringRequest, execute

    bus = _Bus()
    deps = _deps(scorer=_Scorer({}, score=77), bus=bus, loader=_Loader([_job()]))

    await execute(ScoringRequest(candidate_id=CANDIDATE), deps, attempt=1)

    (event,) = bus.published
    assert event.payload == {"job_id": str(_job().id), "score": 77}
    assert "dimension_scores" not in event.payload


async def test_a_rubric_the_analysis_reports_as_nothing_is_not_published() -> None:
    """A v1 analysis says "no rubric", and the event says nothing extra."""
    from app.workers.scoring import ScoringRequest, execute

    bus = _Bus()
    analysis = _analysis()
    analysis.pop("dimension_scores")
    deps = _deps(scorer=_Scorer(analysis), bus=bus, loader=_Loader([_job()]))

    await execute(ScoringRequest(candidate_id=CANDIDATE), deps, attempt=1)

    (event,) = bus.published
    assert "dimension_scores" not in event.payload


async def test_a_rubric_that_is_not_a_list_of_mappings_is_not_published() -> None:
    """A hook is free to say whatever it likes in `details`; the event is not.

    The projection reads the shape rather than assuming it, so details
    that are prose — or a rubric that is not the list of mappings
    `FitScore.to_dict()` produces — publish nothing extra rather than a
    malformed event.
    """
    from app.workers.scoring import ScoringRequest, execute

    bus = _Bus()
    deps = _deps(
        scorer=_Scorer({"dimension_scores": "all five, roughly"}),
        bus=bus,
        loader=_Loader([_job()]),
    )

    result = await execute(ScoringRequest(candidate_id=CANDIDATE), deps, attempt=1)

    (event,) = bus.published
    assert "dimension_scores" not in event.payload
    assert result.scored == 1
