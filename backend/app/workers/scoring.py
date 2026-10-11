"""The scoring task (spec §15, §65).

Scoring a shortlist off the request path, through the same `JobScorer` hook the
discovery pipeline calls. The loop body is the pipeline's: one `score` per
posting, one `job.scored` published per outcome, built by the pipeline's own
`job_scored` factory. If that hook is the only place a score is produced in the
tree, this task is the only other place it is produced, and both publish the
same event name — so a subscriber cannot tell which produced a score, which is
the correct outcome.

The outcome carries more than the number: the hook reports its whole analysis,
and the five-dimension rubric inside it is published on the same event in the
bounded form the factory defines. A hook that reports no analysis publishes
nothing new, which is what keeps the event additive.

Two adapters are constructor arguments rather than guesses, because the tree has
neither wired: `JobScorer` has no production implementation, and nothing maps a
stored `JobRecord` back to a `Job`. Both are ports (`ScoringDeps.scorer`,
`ScoringDeps.loader`) with an honest empty answer when absent, so a scheduled
run records `scored: 0` and succeeds instead of failing against a missing
adapter. `build_runtime` is where a deployment supplies them.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from app.config.settings import Settings
from app.domain.common.clock import Clock, IdGenerator
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId
from app.domain.job.events import JOB_SCORED, JobScorer, ScoreOutcome, job_scored
from app.domain.job.job import Job
from app.domain.job_search.preferences import SearchPreferences
from app.domain.ports import EventBus
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.queue.celery_app import celery_app
from app.workers.checkpoints import (
    STATUS_SUCCEEDED,
    WorkflowRunWriter,
    record_failure,
)
from app.workers.names import SCORING_QUEUE, SCORING_TASK
from app.workers.runtime import WorkerRuntime, get_runtime

TASK_NAME = SCORING_TASK
QUEUE = SCORING_QUEUE


@dataclass(frozen=True, slots=True)
class ScoringRequest:
    """Which postings to score, and against whose preferences.

    `job_ids` empty means "every posting this candidate has", which is what a
    scheduled re-score after a preference change means. An explicit list is what
    a user pressing "re-score this one" means. Both are the same loop.
    """

    candidate_id: CandidateId
    job_ids: tuple[str, ...] = ()
    trace_id: str | None = None

    def to_payload(self) -> dict[str, Any]:
        """The JSON body this task accepts back."""
        return {
            "candidate_id": str(self.candidate_id),
            "job_ids": list(self.job_ids),
            "trace_id": self.trace_id,
        }

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> ScoringRequest:
        """Read a task argument. Raises rather than defaulting a missing key."""
        try:
            job_ids = payload.get("job_ids") or ()
            if isinstance(job_ids, str) or not isinstance(job_ids, Sequence):
                raise TypeError("job_ids must be a list")
            return cls(
                candidate_id=CandidateId(str(payload["candidate_id"])),
                job_ids=tuple(str(item) for item in job_ids),
                trace_id=(str(payload["trace_id"]) if payload.get("trace_id") else None),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"unusable scoring task payload: {exc}") from exc


@dataclass(frozen=True, slots=True)
class ScoringResult:
    """How many postings were scored, and by what hook."""

    requested: int
    scored: int
    scorer: str = ""
    workflow_run_id: str = ""
    scores: dict[str, int] = field(default_factory=dict)

    def to_payload(self) -> dict[str, Any]:
        """The JSON body of a completed task."""
        return {
            "requested": self.requested,
            "scored": self.scored,
            "scorer": self.scorer,
            "workflow_run_id": self.workflow_run_id,
            "scores": dict(self.scores),
        }


@runtime_checkable
class PostingLoader(Protocol):
    """Loads the postings a scoring run should cover.

    A port because the tree stores `JobRecord` and scores `Job`, and no mapper
    between the two exists yet. A deployment that adds the mapper implements
    this and the loop below needs no change.
    """

    async def postings(
        self, *, candidate_id: CandidateId, job_ids: Sequence[str] = ()
    ) -> tuple[Job, ...]:
        """The postings to score, newest first when `job_ids` is empty."""
        ...


@dataclass(frozen=True, slots=True)
class ScoringDeps:
    """The collaborators the task uses."""

    uow_factory: Callable[[], SqlAlchemyUnitOfWork]
    run_writer: Callable[[SqlAlchemyUnitOfWork], WorkflowRunWriter]
    events: EventBus
    settings: Settings
    clock: Clock
    ids: IdGenerator
    scorer: JobScorer | None = None
    loader: PostingLoader | None = None

    @classmethod
    def of(cls, runtime: WorkerRuntime) -> ScoringDeps:
        """The production wiring, from the worker runtime."""
        return cls(
            uow_factory=runtime.uow_factory,
            run_writer=runtime.run_writer,
            events=runtime.events,
            settings=runtime.settings,
            clock=runtime.clock,
            ids=runtime.ids,
            scorer=runtime.scorer,
        )

    @property
    def max_attempts(self) -> int:
        """How many deliveries this task gets."""
        return self.settings.applications.max_retries + 1


async def score(
    request: ScoringRequest,
    deps: ScoringDeps,
    *,
    run_id: str,
) -> ScoringResult:
    """Score the requested postings and publish one `job.scored` per outcome."""
    preferences = await _preferences(request, deps)
    if deps.scorer is None or deps.loader is None:
        return ScoringResult(requested=0, scored=0, workflow_run_id=run_id)
    jobs = await deps.loader.postings(candidate_id=request.candidate_id, job_ids=request.job_ids)
    scores: dict[str, int] = {}
    for job in jobs:
        outcome = await deps.scorer.score(job, preferences=preferences)
        scores[str(job.id)] = outcome.score
        await deps.events.publish(
            _scored_event(
                candidate_id=request.candidate_id,
                job=job,
                outcome=outcome,
                trace_id=request.trace_id,
                clock=deps.clock,
            )
        )
    return ScoringResult(
        requested=len(jobs),
        scored=len(scores),
        scorer=getattr(deps.scorer, "name", type(deps.scorer).__name__),
        workflow_run_id=run_id,
        scores=scores,
    )


def _scored_event(
    *,
    candidate_id: CandidateId,
    job: Job,
    outcome: ScoreOutcome,
    trace_id: str | None,
    clock: Clock,
) -> Any:
    """The pipeline's own `job.scored` event, built by its own factory.

    The rubric travels when the hook reported one. `outcome.details`
    is the analysis the hook returned — the full `FitScore`
    projection for the cascade — and the bounded projection of it
    is what the factory puts on the wire, so a hook that reports no
    analysis at all publishes the payload it always did.
    """
    return job_scored(
        occurred_at=clock.now(),
        candidate_id=candidate_id,
        job=job,
        score=outcome.score,
        dimension_scores=_reported_rubric(outcome),
        trace_id=trace_id,
    )


def _reported_rubric(outcome: ScoreOutcome) -> tuple[Mapping[str, Any], ...] | None:
    """The rubric a scoring outcome reported, or `None` when it reported none.

    `ScoreOutcome.details` is free-form by design — it is whatever the
    hook wants to say — so the shape is read rather than assumed: a
    missing key, a value that is not a list, or an entry that is not a
    mapping means this hook said nothing about the five dimensions.
    """
    reported = getattr(outcome, "details", None)
    if not isinstance(reported, Mapping):
        return None
    dimensions = reported.get("dimension_scores")
    if not isinstance(dimensions, list):
        return None
    return tuple(entry for entry in dimensions if isinstance(entry, Mapping))


async def _preferences(request: ScoringRequest, deps: ScoringDeps) -> SearchPreferences:
    """The candidate's saved preferences, or the defaults."""
    async with deps.uow_factory() as uow:
        repositories = uow.repositories
        if repositories is None:
            raise PermanentError("the UnitOfWork is not active")
        stored = await repositories.settings.get(request.candidate_id)
        await uow.commit()
    return stored[0] if stored is not None else SearchPreferences.defaults()


async def execute(
    request: ScoringRequest,
    deps: ScoringDeps,
    *,
    attempt: int,
    task: Any | None = None,
) -> ScoringResult:
    """One delivery of the task, with the run bookkeeping around it."""
    async with deps.uow_factory() as uow:
        run = await deps.run_writer(uow).open(
            candidate_id=request.candidate_id,
            kind="scoring",
            celery_task_id=getattr(getattr(task, "request", None), "id", None),
        )
        await uow.commit()
    try:
        result = await score(request, deps, run_id=run.id)
    except Exception as error:
        async with deps.uow_factory() as uow:
            decision = await record_failure(
                deps.run_writer(uow),
                run_id=run.id,
                attempt=attempt,
                error=error,
                max_attempts=deps.max_attempts,
            )
            await uow.commit()
        if decision.retry and task is not None:
            raise task.retry(exc=error, countdown=decision.countdown) from error
        raise
    async with deps.uow_factory() as uow:
        await deps.run_writer(uow).attempt(run.id, attempt=attempt, retry=False, error_code=None)
        await deps.run_writer(uow).finish(
            run.id, status=STATUS_SUCCEEDED, payload=result.to_payload()
        )
        await uow.commit()
    return result


def _score_jobs(self: Any, payload: Mapping[str, Any]) -> dict[str, Any]:
    """The Celery entry point. Registered on the `scoring` queue by name."""
    return asyncio.run(
        execute(
            ScoringRequest.from_payload(payload),
            ScoringDeps.of(get_runtime()),
            attempt=int(getattr(self.request, "retries", 0)) + 1,
            task=self,
        )
    ).to_payload()


#: The Celery task object. Typed by hand because `celery_app.task` is
#: untyped and `mypy --strict` refuses an untyped decorator.
score_jobs: Callable[[Any, Mapping[str, Any]], dict[str, Any]] = celery_app.task(
    bind=True, name=TASK_NAME, ignore_result=False
)(_score_jobs)


__all__ = [
    "JOB_SCORED",
    "QUEUE",
    "TASK_NAME",
    "PostingLoader",
    "ScoringDeps",
    "ScoringRequest",
    "ScoringResult",
    "execute",
    "score",
    "score_jobs",
]
