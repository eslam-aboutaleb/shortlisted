"""Persisting domain events (spec §59).

`workflow_events` started life as the *index* a worker run writes its own steps
into, and general event persistence was left to this module. The two are kept
apart on purpose:

* `app.workers.checkpoints.SqlWorkflowRunStore` writes a run's own progress -
  `worker.checkpoint`, `worker.attempt`, `worker.result` - and owns the run
  row's lifecycle;
* this store writes **any** domain event against a run, so the timeline of an
  application is the sum of both rather than the worker's steps alone.

**The schema constrains the design, so the design says so out loud.**
`workflow_events.workflow_id` is `NOT NULL` with a foreign key to
`workflow_runs`, ondelete `CASCADE`. A domain event that belongs to no run
therefore *cannot* be written: there is no row to hang it from. Rather than
insert a synthetic run to satisfy the constraint - which would invent workflow
history nobody ran - `record` refuses with a `PermanentError` that names the
column. The store opens one run per `(candidate, kind)` on demand, so a caller
that wants general events has a run to hang them from, and `runs` tells them
which.

**Idempotency is enforced by a lookup, not by a constraint.** There is no unique
index on `(candidate_id, idempotency_key)`, so a replayed publish would write a
second row. `record` checks for the key first inside the caller's transaction
and reports whether it wrote anything. That is weaker than a constraint and the
docstring says so; the alternative - adding a migration - is not this module's
to make.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, cast

from app.domain.common.errors import PermanentError
from app.domain.common.ids import ApplicationId, CandidateId
from app.domain.ports import DomainEvent
from app.infrastructure.db.models import WorkflowEvent as WorkflowEventModel
from app.infrastructure.db.models import WorkflowRun as WorkflowRunModel

logger = logging.getLogger(__name__)

#: `workflow_runs.status`, mirrored from the check constraint on the column.
STATUS_RUNNING: Final[str] = "RUNNING"

#: The `kind` of the run a general domain event is attached to. One per
#: candidate: these events are not a work step, so borrowing a worker's `kind`
#: would misreport what ran.
EVENT_LOG_KIND: Final[str] = "domain_event_log"

_HASH_SEPARATOR: Final[str] = "\x1f"


@dataclass(frozen=True, slots=True)
class RecordedEvent:
    """One persisted event, or the reason nothing was written."""

    workflow_id: str
    name: str
    #: False when the idempotency key had already been written.
    written: bool
    idempotency_key: str | None = None
    event_id: str | None = None


def idempotency_key_for(event: DomainEvent) -> str:
    """A replay-stable key for one domain event.

    Derived from what makes the event itself - its name, candidate, trace id,
    application and the instant it happened - so publishing the same event twice
    collides rather than duplicating, while two genuinely different events at
    the same trace do not.
    """
    parts = (
        str(event.name),
        str(event.candidate_id),
        str(event.trace_id),
        str(event.application_id or ""),
        str(event.job_id or ""),
        event.occurred_at.isoformat(),
        _canonical(event.payload),
    )
    return hashlib.sha256(_HASH_SEPARATOR.join(parts).encode("utf-8")).hexdigest()[:40]


def _canonical(payload: Mapping[str, Any] | None) -> str:
    """A stable rendering of a payload, order-independent."""
    if not payload:
        return ""
    import json

    return json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))


class SqlWorkflowEventStore:
    """General-purpose `workflow_events` writer, over the caller's session."""

    def __init__(self, session: Any) -> None:
        self._session = session
        self._runs: dict[str, WorkflowRunModel] = {}

    async def record(
        self,
        event: DomainEvent,
        *,
        workflow_id: str | None = None,
        idempotency_key: str | None = None,
        step_index: int = 0,
    ) -> RecordedEvent:
        """Write one event, or report that its key was already written.

        A caller that re-publishes after a crash gets `written=False` rather
        than a second row, so the timeline stays a set of facts rather than a
        count of how many times the process retried.
        """
        run = await self._require_run(event, workflow_id=workflow_id)
        key = idempotency_key or idempotency_key_for(event)
        if await self._already_written(run.id, key):
            return RecordedEvent(
                workflow_id=str(run.id), name=str(event.name), written=False, idempotency_key=key
            )
        row = WorkflowEventModel(
            id=uuid.uuid4(),
            candidate_id=str(run.candidate_id),
            workflow_id=run.id,
            step_index=step_index,
            name=str(event.name),
            status=STATUS_RUNNING,
            payload=_payload_of(event),
            occurred_at=event.occurred_at,
            idempotency_key=key,
        )
        self._session.add(row)
        await self._session.flush()
        return RecordedEvent(
            workflow_id=str(run.id),
            name=str(event.name),
            written=True,
            idempotency_key=key,
            event_id=str(row.id),
        )

    async def run_for(
        self,
        candidate_id: CandidateId,
        *,
        application_id: ApplicationId | None = None,
    ) -> str:
        """The candidate's event-log run, opened on first use.

        Reused rather than recreated, so `record` called from ten places in one
        process still produces one run and one coherent timeline.
        """
        if application_id is not None:
            existing = await self._find_run(
                candidate_id, kind=EVENT_LOG_KIND, application_id=application_id
            )
        else:
            existing = await self._find_run(candidate_id, kind=EVENT_LOG_KIND)
        if existing is not None:
            return str(existing.id)
        now = _now()
        row = WorkflowRunModel(
            id=uuid.uuid4(),
            candidate_id=str(candidate_id),
            kind=EVENT_LOG_KIND,
            status=STATUS_RUNNING,
            application_id=uuid.UUID(str(application_id)) if application_id else None,
            is_paused=False,
            started_at=now,
        )
        self._session.add(row)
        await self._session.flush()
        self._runs[str(row.id)] = row
        return str(row.id)

    async def events_for(self, workflow_id: str) -> tuple[RecordedEvent, ...]:
        """Every event on a run, in the order it happened."""
        from sqlalchemy import select

        rows = (
            (
                await self._session.execute(
                    select(WorkflowEventModel)
                    .where(WorkflowEventModel.workflow_id == uuid.UUID(workflow_id))
                    .order_by(WorkflowEventModel.occurred_at, WorkflowEventModel.step_index)
                )
            )
            .scalars()
            .all()
        )
        return tuple(
            RecordedEvent(
                workflow_id=workflow_id,
                name=str(row.name),
                written=True,
                idempotency_key=row.idempotency_key,
                event_id=str(row.id),
            )
            for row in rows
        )

    async def _require_run(
        self, event: DomainEvent, *, workflow_id: str | None
    ) -> WorkflowRunModel:
        """The run an event hangs from, refusing rather than inventing one."""
        if workflow_id is not None:
            row = self._runs.get(workflow_id)
            if row is None:
                row = await self._find_run_by_id(workflow_id)
            if row is None:
                raise PermanentError(
                    "the workflow run does not exist, so its event cannot be recorded",
                    details={"workflow_id": workflow_id},
                )
            return row
        resolved = await self.run_for(event.candidate_id, application_id=event.application_id)
        row = self._runs.get(resolved)
        assert row is not None  # `run_for` caches what it just opened
        return row

    async def _already_written(self, workflow_id: Any, key: str) -> bool:
        from sqlalchemy import select

        found = (
            await self._session.execute(
                select(WorkflowEventModel.id).where(
                    WorkflowEventModel.workflow_id == workflow_id,
                    WorkflowEventModel.idempotency_key == key,
                )
            )
        ).scalar_one_or_none()
        return found is not None

    async def _find_run_by_id(self, workflow_id: str) -> WorkflowRunModel | None:
        from sqlalchemy import select

        try:
            identifier = uuid.UUID(workflow_id)
        except ValueError:
            raise PermanentError(
                "a workflow id that is not a uuid cannot name a run",
                details={"workflow_id": workflow_id},
            ) from None
        row = cast(
            "WorkflowRunModel | None",
            (
                await self._session.execute(
                    select(WorkflowRunModel).where(WorkflowRunModel.id == identifier)
                )
            ).scalar_one_or_none(),
        )
        if row is not None:
            self._runs[workflow_id] = row
        return row

    async def _find_run(
        self,
        candidate_id: CandidateId,
        *,
        kind: str,
        application_id: ApplicationId | None = None,
    ) -> WorkflowRunModel | None:
        from sqlalchemy import select

        statement = select(WorkflowRunModel).where(
            WorkflowRunModel.candidate_id == str(candidate_id),
            WorkflowRunModel.kind == kind,
        )
        if application_id is not None:
            statement = statement.where(
                WorkflowRunModel.application_id == uuid.UUID(str(application_id))
            )
        row = cast(
            "WorkflowRunModel | None",
            (await self._session.execute(statement.order_by(WorkflowRunModel.created_at).limit(1)))
            .scalars()
            .first(),
        )
        if row is not None:
            self._runs[str(row.id)] = row
        return row


def _payload_of(event: DomainEvent) -> dict[str, Any]:
    """The event's payload plus the ids that make it attributable.

    Identifiers, not content: the payload of a domain event is a set of ids by
    construction, and this copy does not widen it.
    """
    payload: dict[str, Any] = dict(event.payload)
    for key, value in (
        ("application_id", event.application_id),
        ("job_id", event.job_id),
        ("trace_id", event.trace_id),
    ):
        if value is not None:
            payload.setdefault(key, str(value))
    return payload


def _now() -> Any:
    from app.domain.common.clock import SystemClock

    return SystemClock().now()


class InMemoryWorkflowEventStore:
    """The same verbs in memory, for a unit test with no database."""

    def __init__(self) -> None:
        self.events: list[RecordedEvent] = []
        self.runs: dict[str, str] = {}

    async def record(
        self,
        event: DomainEvent,
        *,
        workflow_id: str | None = None,
        idempotency_key: str | None = None,
        step_index: int = 0,
    ) -> RecordedEvent:
        del step_index
        run = workflow_id or self.runs.setdefault(str(event.candidate_id), str(uuid.uuid4()))
        key = idempotency_key or idempotency_key_for(event)
        if any(stored.idempotency_key == key for stored in self.events):
            return RecordedEvent(
                workflow_id=run, name=str(event.name), written=False, idempotency_key=key
            )
        recorded = RecordedEvent(
            workflow_id=run,
            name=str(event.name),
            written=True,
            idempotency_key=key,
            event_id=str(uuid.uuid4()),
        )
        self.events.append(recorded)
        return recorded

    async def events_for(self, workflow_id: str) -> tuple[RecordedEvent, ...]:
        return tuple(stored for stored in self.events if stored.workflow_id == workflow_id)


__all__ = [
    "EVENT_LOG_KIND",
    "STATUS_RUNNING",
    "InMemoryWorkflowEventStore",
    "RecordedEvent",
    "SqlWorkflowEventStore",
    "idempotency_key_for",
]
