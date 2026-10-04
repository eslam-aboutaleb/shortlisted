"""Worker runs: `workflow_runs`, `workflow_events`, and resuming (spec §31, §44).

A worker task is a process that can die at any instruction. What makes that
recoverable is that the run is a row before the work starts, and that the run's
*position* is written through the same checkpoint store Plan 09 already owns
(`infrastructure/browser/checkpoint_store.py`, `browser_sessions.checkpoint`).
This module therefore does not invent a second checkpoint mechanism: it records
positions through `SessionCheckpointStore` and records in the run log only
enough to find them again — which session the position belongs to.

Two things are deliberately separated:

* **The position** lives in `browser_sessions.checkpoint`. It is the truth, and
  the engine's resume reads it from there.
* **The index** lives in `workflow_events`, one `worker.checkpoint` row per
  recorded position. It answers "which session was this run using", which the
  column alone cannot: `SessionCheckpointStore.load` is keyed by
  `(application_id, session_id)` and a worker that restarted does not know the
  session id it had.

The event seam is narrow on purpose. `workflow_events` is a general-purpose
stream and Plan 14 owns writing it; this module writes four names
(`worker.attempt`, `worker.checkpoint`, `worker.result`, `worker.paused`) and
Plan 14 may subscribe to them without this module changing.

The store takes its `AsyncSession` from the caller, so every call runs inside a
transaction the caller owns. Nothing here opens a connection, and importing the
module opens no broker and no Redis client.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Final, Protocol, runtime_checkable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.application.execute import SessionCheckpointStore
from app.application.application.interrupts import ExecutionCheckpoint
from app.domain.common.clock import Clock, SystemClock
from app.domain.common.errors import (
    NON_RETRYABLE,
    DomainError,
    PermanentError,
    TransientError,
)
from app.domain.common.ids import ApplicationId, CandidateId, JobId
from app.infrastructure.db.models import WorkflowEvent as WorkflowEventModel
from app.infrastructure.db.models import WorkflowRun as WorkflowRunModel

# ---------------------------------------------------------------------------
# `workflow_runs.status`
# ---------------------------------------------------------------------------

#: Mirrors the check constraint `v0002_phase1_schema` put on the column. The
#: test asserts the two agree, so a new status cannot be used here without the
#: database accepting it.
WORKFLOW_RUN_STATUSES: Final[frozenset[str]] = frozenset(
    {"PENDING", "RUNNING", "PAUSED", "SUCCEEDED", "FAILED", "CANCELLED"}
)

STATUS_PENDING: Final[str] = "PENDING"
STATUS_RUNNING: Final[str] = "RUNNING"
STATUS_PAUSED: Final[str] = "PAUSED"
STATUS_SUCCEEDED: Final[str] = "SUCCEEDED"
STATUS_FAILED: Final[str] = "FAILED"
STATUS_CANCELLED: Final[str] = "CANCELLED"

#: A run in one of these statuses will not move again on its own. A process
#: that died mid-task leaves a `RUNNING` row, which is what `stranded()` finds.
TERMINAL_WORKFLOW_STATUSES: Final[frozenset[str]] = frozenset(
    {STATUS_SUCCEEDED, STATUS_FAILED, STATUS_CANCELLED}
)


class WorkflowEventName:
    """The event names this module writes.

    Named here rather than inlined so a subscriber (Plan 14) has one place to
    import them from, and so a typo is an attribute error at import time.
    """

    ATTEMPT: Final[str] = "worker.attempt"
    CHECKPOINT: Final[str] = "worker.checkpoint"
    RESULT: Final[str] = "worker.result"
    PAUSED: Final[str] = "worker.paused"
    RESUMED: Final[str] = "worker.resumed"


CHECKPOINT_EVENT: Final[str] = WorkflowEventName.CHECKPOINT


# ---------------------------------------------------------------------------
# Rows
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WorkflowRun:
    """One worker run, as `workflow_runs` holds it."""

    id: str
    candidate_id: CandidateId
    kind: str
    status: str
    application_id: ApplicationId | None = None
    job_id: JobId | None = None
    celery_task_id: str | None = None
    is_paused: bool = False
    pause_reason: str | None = None
    error: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


def _run_of(row: WorkflowRunModel) -> WorkflowRun:
    return WorkflowRun(
        id=str(row.id),
        candidate_id=CandidateId(str(row.candidate_id)),
        kind=str(row.kind),
        status=str(row.status),
        application_id=(
            ApplicationId(str(row.application_id)) if row.application_id is not None else None
        ),
        job_id=JobId(str(row.job_id)) if row.job_id is not None else None,
        celery_task_id=row.celery_task_id,
        is_paused=bool(row.is_paused),
        pause_reason=row.pause_reason,
        error=row.error,
        started_at=row.started_at,
        finished_at=row.finished_at,
    )


@runtime_checkable
class WorkflowRunWriter(Protocol):
    """What a worker task needs from the run log.

    A protocol so a task can be tested against a double, and so this module's
    SQL is reachable only through the names a task actually uses.
    """

    async def open(
        self,
        *,
        candidate_id: CandidateId,
        kind: str,
        application_id: ApplicationId | None = None,
        job_id: JobId | None = None,
        celery_task_id: str | None = None,
    ) -> WorkflowRun:
        """Write the run row, in `RUNNING`, before any work begins."""
        ...

    async def event(
        self,
        run_id: str,
        name: str,
        *,
        payload: Mapping[str, Any] | None = None,
        step_index: int = 0,
    ) -> None:
        """Append one event to the run's log."""
        ...

    async def attempt(
        self,
        run_id: str,
        *,
        attempt: int,
        retry: bool,
        countdown: float | None = None,
        error_code: str | None = None,
    ) -> None:
        """Record one delivery attempt and whether it will be retried."""
        ...

    async def finish(
        self,
        run_id: str,
        *,
        status: str,
        error_code: str | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> None:
        """Move the run to a terminal status and stamp `finished_at`."""
        ...

    async def checkpoint(self, run_id: str, checkpoint: ExecutionCheckpoint) -> None:
        """Persist a position through the checkpoint store and index it."""
        ...

    async def mark_paused(self, run_id: str, *, reason: str) -> None:
        """Record that the run stopped for the candidate."""
        ...

    async def resume_point(self, run_id: str) -> ExecutionCheckpoint | None:
        """The position the run should continue from, or `None`."""
        ...

    async def get(self, run_id: str) -> WorkflowRun | None:
        """One run by id."""
        ...

    async def runs_for_application(self, application_id: ApplicationId) -> tuple[WorkflowRun, ...]:
        """The runs recorded against one application, newest first."""
        ...

    async def stranded(self) -> tuple[WorkflowRun, ...]:
        """Runs still marked `RUNNING`; a dead worker leaves exactly these."""
        ...


# ---------------------------------------------------------------------------
# Pure resume selection
# ---------------------------------------------------------------------------


def resume_point_from_events(events: Iterable[Mapping[str, Any]]) -> ExecutionCheckpoint | None:
    """The last position the run recorded, or `None` if it never recorded one.

    The newest qualifying event wins, and the input is walked to the end
    regardless of order, so a log that arrives out of step index still resumes
    at the position that was written last.
    """
    found: ExecutionCheckpoint | None = None
    for event in events:
        if event.get("name") != CHECKPOINT_EVENT:
            continue
        found = _checkpoint_of(event.get("payload"))
    return found


def _checkpoint_of(payload: Any) -> ExecutionCheckpoint:
    """One event's checkpoint payload, as the type the engine consumes."""
    if not isinstance(payload, Mapping):
        raise PermanentError(
            "the recorded checkpoint carries no position",
            details={"payload_type": type(payload).__name__},
        )
    inner = payload.get("checkpoint", payload)
    if not isinstance(inner, Mapping):
        raise PermanentError(
            "the recorded checkpoint carries no position",
            details={"payload_type": type(inner).__name__},
        )
    return ExecutionCheckpoint.from_payload(inner)


# ---------------------------------------------------------------------------
# SQL adapter
# ---------------------------------------------------------------------------


class SqlWorkflowRunStore:
    """`workflow_runs` and `workflow_events`, over the caller's session.

    The checkpoint column is written through `SessionCheckpointStore` — Plan
    09's port, whose SQL implementation owns the `browser_sessions` mapping.
    This class never writes that column itself.
    """

    def __init__(
        self,
        session: AsyncSession,
        *,
        checkpoints: SessionCheckpointStore,
        clock: Clock,
    ) -> None:
        self._session = session
        self._checkpoints = checkpoints
        self._clock = clock
        self._opened: dict[str, WorkflowRunModel] = {}

    async def open(
        self,
        *,
        candidate_id: CandidateId,
        kind: str,
        application_id: ApplicationId | None = None,
        job_id: JobId | None = None,
        celery_task_id: str | None = None,
    ) -> WorkflowRun:
        now = self._clock.now()
        row = WorkflowRunModel(
            id=uuid.uuid4(),
            candidate_id=str(candidate_id),
            kind=kind,
            status=STATUS_RUNNING,
            application_id=uuid.UUID(str(application_id)) if application_id is not None else None,
            job_id=uuid.UUID(str(job_id)) if job_id is not None else None,
            celery_task_id=celery_task_id,
            is_paused=False,
            started_at=now,
        )
        self._session.add(row)
        self._opened[str(row.id)] = row
        return _run_of(row)

    async def event(
        self,
        run_id: str,
        name: str,
        *,
        payload: Mapping[str, Any] | None = None,
        step_index: int = 0,
    ) -> None:
        run = await self._require(run_id)
        self._session.add(
            WorkflowEventModel(
                id=uuid.uuid4(),
                candidate_id=str(run.candidate_id),
                workflow_id=uuid.UUID(run_id),
                step_index=step_index,
                name=name,
                status=run.status,
                payload=dict(payload or {}),
                occurred_at=self._clock.now(),
            )
        )

    async def attempt(
        self,
        run_id: str,
        *,
        attempt: int,
        retry: bool,
        countdown: float | None = None,
        error_code: str | None = None,
    ) -> None:
        await self.event(
            run_id,
            WorkflowEventName.ATTEMPT,
            payload={
                "attempt": attempt,
                "retry": retry,
                "countdown": countdown,
                "error_code": error_code,
            },
        )

    async def finish(
        self,
        run_id: str,
        *,
        status: str,
        error_code: str | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> None:
        if status not in WORKFLOW_RUN_STATUSES:
            raise PermanentError(
                "unknown workflow run status",
                details={"status": status, "known": sorted(WORKFLOW_RUN_STATUSES)},
            )
        row = await self._require(run_id)
        row.status = status
        row.finished_at = self._clock.now()
        row.is_paused = False
        # The taxonomy code, never the message: an exception message may carry
        # a posting's text, and this column is read by the run list in the UI.
        row.error = error_code
        await self.event(run_id, WorkflowEventName.RESULT, payload=payload)

    async def checkpoint(self, run_id: str, checkpoint: ExecutionCheckpoint) -> None:
        await self._checkpoints.save(checkpoint)
        await self.event(
            run_id,
            CHECKPOINT_EVENT,
            payload={"checkpoint": checkpoint.to_payload()},
            step_index=checkpoint.step_index,
        )

    async def mark_paused(self, run_id: str, *, reason: str) -> None:
        row = await self._require(run_id)
        row.status = STATUS_PAUSED
        row.is_paused = True
        row.pause_reason = reason
        row.finished_at = None
        await self.event(run_id, WorkflowEventName.PAUSED, payload={"reason": reason})

    async def mark_resumed(self, run_id: str) -> None:
        row = await self._require(run_id)
        row.status = STATUS_RUNNING
        row.is_paused = False
        row.pause_reason = None
        await self.event(run_id, WorkflowEventName.RESUMED)

    async def resume_point(self, run_id: str) -> ExecutionCheckpoint | None:
        result = await self._session.execute(
            select(WorkflowEventModel)
            .where(
                WorkflowEventModel.workflow_id == uuid.UUID(run_id),
                WorkflowEventModel.name == CHECKPOINT_EVENT,
            )
            .order_by(WorkflowEventModel.step_index, WorkflowEventModel.occurred_at)
        )
        events = [{"name": row.name, "payload": row.payload} for row in result.scalars().all()]
        indexed = resume_point_from_events(events)
        if indexed is None:
            return None
        stored = await self._checkpoints.load(
            application_id=indexed.application_id,
            session_id=indexed.session_id,
        )
        return stored

    async def get(self, run_id: str) -> WorkflowRun | None:
        row = (
            await self._session.execute(
                select(WorkflowRunModel).where(WorkflowRunModel.id == uuid.UUID(run_id))
            )
        ).scalar_one_or_none()
        return None if row is None else _run_of(row)

    async def runs_for_application(self, application_id: ApplicationId) -> tuple[WorkflowRun, ...]:
        result = await self._session.execute(
            select(WorkflowRunModel)
            .where(WorkflowRunModel.application_id == uuid.UUID(str(application_id)))
            .order_by(WorkflowRunModel.created_at, WorkflowRunModel.id)
        )
        return tuple(_run_of(row) for row in result.scalars().all())

    async def stranded(self) -> tuple[WorkflowRun, ...]:
        result = await self._session.execute(
            select(WorkflowRunModel)
            .where(WorkflowRunModel.status == STATUS_RUNNING)
            .order_by(WorkflowRunModel.created_at, WorkflowRunModel.id)
        )
        return tuple(_run_of(row) for row in result.scalars().all())

    async def _require(self, run_id: str) -> WorkflowRunModel:
        row = self._opened.get(run_id)
        if row is not None:
            return row
        row = (
            await self._session.execute(
                select(WorkflowRunModel).where(WorkflowRunModel.id == uuid.UUID(run_id))
            )
        ).scalar_one_or_none()
        if row is None:
            raise PermanentError(
                "the workflow run does not exist",
                details={"run_id": run_id},
            )
        self._opened[run_id] = row
        return row


class InMemoryWorkflowRunStore:
    """The run log in memory: a unit-test double with the same verbs.

    It is not a second implementation of the SQL, only the queue of rows a test
    asserts against, so a task can be exercised without a database.
    """

    def __init__(self, clock: Clock | None = None) -> None:
        self._clock = clock or SystemClock()
        self.runs: dict[str, WorkflowRun] = {}
        self.events: list[dict[str, Any]] = []
        self.checkpoints: dict[tuple[str, str], ExecutionCheckpoint] = {}

    async def open(
        self,
        *,
        candidate_id: CandidateId,
        kind: str,
        application_id: ApplicationId | None = None,
        job_id: JobId | None = None,
        celery_task_id: str | None = None,
    ) -> WorkflowRun:
        run = WorkflowRun(
            id=str(uuid.uuid4()),
            candidate_id=candidate_id,
            kind=kind,
            status=STATUS_RUNNING,
            application_id=application_id,
            job_id=job_id,
            celery_task_id=celery_task_id,
            started_at=self._clock.now(),
        )
        self.runs[run.id] = run
        return run

    async def event(
        self,
        run_id: str,
        name: str,
        *,
        payload: Mapping[str, Any] | None = None,
        step_index: int = 0,
    ) -> None:
        self.events.append(
            {
                "run_id": run_id,
                "name": name,
                "payload": dict(payload or {}),
                "step_index": step_index,
            }
        )

    async def attempt(
        self,
        run_id: str,
        *,
        attempt: int,
        retry: bool,
        countdown: float | None = None,
        error_code: str | None = None,
    ) -> None:
        await self.event(
            run_id,
            WorkflowEventName.ATTEMPT,
            payload={
                "attempt": attempt,
                "retry": retry,
                "countdown": countdown,
                "error_code": error_code,
            },
        )

    async def finish(
        self,
        run_id: str,
        *,
        status: str,
        error_code: str | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> None:
        current = self.runs[run_id]
        self.runs[run_id] = WorkflowRun(
            id=current.id,
            candidate_id=current.candidate_id,
            kind=current.kind,
            status=status,
            application_id=current.application_id,
            job_id=current.job_id,
            celery_task_id=current.celery_task_id,
            is_paused=False,
            pause_reason=current.pause_reason,
            error=error_code,
            started_at=current.started_at,
            finished_at=self._clock.now(),
        )
        await self.event(run_id, WorkflowEventName.RESULT, payload=payload)

    async def checkpoint(self, run_id: str, checkpoint: ExecutionCheckpoint) -> None:
        self.checkpoints[(run_id, str(checkpoint.session_id))] = checkpoint
        await self.event(
            run_id,
            CHECKPOINT_EVENT,
            payload={"checkpoint": checkpoint.to_payload()},
            step_index=checkpoint.step_index,
        )

    async def mark_paused(self, run_id: str, *, reason: str) -> None:
        current = self.runs[run_id]
        self.runs[run_id] = replace(
            current, status=STATUS_PAUSED, is_paused=True, pause_reason=reason
        )
        await self.event(run_id, WorkflowEventName.PAUSED, payload={"reason": reason})

    async def resume_point(self, run_id: str) -> ExecutionCheckpoint | None:
        events = [event for event in self.events if event["run_id"] == run_id]
        indexed = resume_point_from_events(events)
        if indexed is None:
            return None
        return self.checkpoints.get((run_id, str(indexed.session_id)))

    async def get(self, run_id: str) -> WorkflowRun | None:
        return self.runs.get(run_id)

    async def runs_for_application(self, application_id: ApplicationId) -> tuple[WorkflowRun, ...]:
        return tuple(run for run in self.runs.values() if run.application_id == application_id)

    async def stranded(self) -> tuple[WorkflowRun, ...]:
        return tuple(run for run in self.runs.values() if run.status == STATUS_RUNNING)


def replace_run(run: WorkflowRun, **changes: Any) -> WorkflowRun:
    """A copy of `run` with fields replaced."""
    return replace(run, **changes)


# ---------------------------------------------------------------------------
# Retry policy
# ---------------------------------------------------------------------------


#: The backoff base. Celery is configured with `task_retry_backoff=True`, whose
#: own base is one second; this is the same number, named so a worker that
#: decides a delay has one place to change it.
DEFAULT_RETRY_BASE_SECONDS: Final[float] = 1.0

#: An unclassified failure is retried exactly once. The taxonomy says so, and
#: "retry once, then surface" is only a bounded promise if the bound is one.
UNKNOWN_ERROR_ATTEMPTS: Final[int] = 2


@dataclass(frozen=True, slots=True)
class RetryDecision:
    """Whether one failed attempt will be tried again, and after how long.

    `countdown` is `None` whenever `retry` is `False`, so a caller cannot read a
    delay for an attempt that will not happen.
    """

    retry: bool
    countdown: float | None
    code: str
    reason: str


def decide_retry(
    error: BaseException,
    *,
    attempt: int,
    max_attempts: int,
    base_delay_seconds: float = DEFAULT_RETRY_BASE_SECONDS,
    max_delay_seconds: float = 600.0,
) -> RetryDecision:
    """Classify a failure with the project's own taxonomy.

    No new classification: `TransientError` is the retryable class,
    `NON_RETRYABLE` never is, `UnknownError` is retried once, and anything that
    is not a `DomainError` at all is treated as unknown rather than optimistically
    as fatal. The delay is exponential in the attempt and clamped, so a run that
    keeps failing backs off instead of hammering the same host.
    """
    code = error.code if isinstance(error, DomainError) else type(error).__name__
    if type(error) in NON_RETRYABLE:
        # `BlockedError` is in this set: a budget or policy refusal is reported as
        # such and is never retried.
        return RetryDecision(False, None, code, "the taxonomy forbids a retry of this class")
    retryable = isinstance(error, TransientError)
    permitted = max_attempts if retryable else min(max_attempts, UNKNOWN_ERROR_ATTEMPTS)
    if attempt >= permitted:
        return RetryDecision(False, None, code, "the attempt budget is spent")
    delay = min(base_delay_seconds * (2 ** (attempt - 1)), max_delay_seconds)
    return RetryDecision(True, delay, code, "a temporary failure; retrying with backoff")


async def record_failure(
    runs: WorkflowRunWriter,
    *,
    run_id: str,
    attempt: int,
    error: BaseException,
    max_attempts: int,
    base_delay_seconds: float = DEFAULT_RETRY_BASE_SECONDS,
    max_delay_seconds: float = 600.0,
) -> RetryDecision:
    """Record the failed attempt on the run, then decide what happens next.

    The run is left `FAILED` on every failure, including one that will be
    retried: the next delivery opens a fresh run, so a run row that still says
    `RUNNING` is what a crashed worker leaves behind, and a failed attempt that
    did not say so is indistinguishable from one.
    """
    decision = decide_retry(
        error,
        attempt=attempt,
        max_attempts=max_attempts,
        base_delay_seconds=base_delay_seconds,
        max_delay_seconds=max_delay_seconds,
    )
    await runs.attempt(
        run_id,
        attempt=attempt,
        retry=decision.retry,
        countdown=decision.countdown,
        error_code=decision.code,
    )
    await runs.finish(run_id, status=STATUS_FAILED, error_code=decision.code)
    return decision


__all__ = [
    "CHECKPOINT_EVENT",
    "DEFAULT_RETRY_BASE_SECONDS",
    "STATUS_CANCELLED",
    "STATUS_FAILED",
    "STATUS_PAUSED",
    "STATUS_PENDING",
    "STATUS_RUNNING",
    "STATUS_SUCCEEDED",
    "TERMINAL_WORKFLOW_STATUSES",
    "UNKNOWN_ERROR_ATTEMPTS",
    "WORKFLOW_RUN_STATUSES",
    "InMemoryWorkflowRunStore",
    "RetryDecision",
    "SqlWorkflowRunStore",
    "WorkflowEventName",
    "WorkflowRun",
    "WorkflowRunWriter",
    "decide_retry",
    "record_failure",
    "resume_point_from_events",
]
