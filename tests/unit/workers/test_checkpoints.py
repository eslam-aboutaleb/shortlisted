"""Unit tests: a worker run is resumable from its checkpoint, never from scratch.

The properties under test:

* a paused run records its position in `browser_sessions.checkpoint` *through*
  `SessionCheckpointStore`, and the run log records which session that
  position belongs to;
* resuming reads the position back out of that column, so a resume continues
  from the page the run stopped on;
* a crashed worker's run is recoverable from `workflow_runs` — its status, its
  kind and its application are all readable without the process that wrote it.

The SQL adapter is exercised through a recording session, so the assertions are
about the statements the store actually issues rather than about a dictionary.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from app.application.application.interrupts import ExecutionCheckpoint, ExecutionPhase
from app.domain.common.clock import FrozenClock
from app.domain.common.errors import PermanentError
from app.domain.common.ids import ApplicationId, CandidateId, JobId, SessionId
from app.infrastructure.browser.checkpoint_store import InMemorySessionCheckpointStore
from app.workers.checkpoints import (
    CHECKPOINT_EVENT,
    STATUS_FAILED,
    STATUS_PAUSED,
    STATUS_RUNNING,
    STATUS_SUCCEEDED,
    WORKFLOW_RUN_STATUSES,
    WorkflowEventName,
    resume_point_from_events,
)

NOW = datetime(2024, 6, 1, 12, 0, tzinfo=UTC)
APPLICATION_ID = ApplicationId("11111111-1111-1111-1111-111111111111")
SESSION_ID = SessionId("22222222-2222-2222-2222-222222222222")
CANDIDATE_ID = CandidateId("candidate-1")


class _Result:
    """The little of `AsyncSession.execute()` a read needs."""

    def __init__(self, rows: Any) -> None:
        self._rows: list[Any] = (
            [] if rows is None else [rows] if not isinstance(rows, list) else rows
        )

    def scalar_one_or_none(self) -> Any:
        return self._rows[0] if self._rows else None

    def scalars(self) -> _Result:
        return self

    def first(self) -> Any:
        return self._rows[0] if self._rows else None

    def all(self) -> list[Any]:
        return list(self._rows)


class _RecordingSession:
    """An `AsyncSession` that records statements and replays canned rows."""

    def __init__(self, *results: list[Any]) -> None:
        self.added: list[Any] = []
        self.statements: list[str] = []
        self.parameters: list[dict[str, Any]] = []
        self._results = list(results)

    async def execute(
        self,
        statement: Any,
        params: Any = None,
    ) -> _Result:
        self.statements.append(str(statement))
        compiled = statement.compile()
        bound = {
            key: value
            for key, value in compiled.params.items()
            if not key.startswith("__")
        }
        self.parameters.append(bound)
        return _Result(self._results.pop(0) if self._results else [])

    def add(self, instance: Any) -> None:
        self.added.append(instance)

    @property
    def sql(self) -> str:
        return "\n".join(self.statements)


def _checkpoint(
    *, step_index: int, phase: ExecutionPhase, url: str
) -> ExecutionCheckpoint:
    return ExecutionCheckpoint(
        application_id=APPLICATION_ID,
        session_id=SESSION_ID,
        step_index=step_index,
        url=url,
        phase=phase,
        ats_name="greenhouse",
        occurred_at=NOW,
    )


def _workflow_run_row(**overrides: Any) -> Any:
    from app.infrastructure.db.models import WorkflowRun as WorkflowRunModel

    defaults: dict[str, Any] = {
        "id": "33333333-3333-3333-3333-333333333333",
        "candidate_id": str(CANDIDATE_ID),
        "kind": "application",
        "status": STATUS_RUNNING,
        "application_id": APPLICATION_ID,
        "job_id": JobId("44444444-4444-4444-4444-444444444444"),
        "celery_task_id": "celery-1",
        "is_paused": False,
        "pause_reason": None,
        "error": None,
        "started_at": NOW,
        "finished_at": None,
        "created_at": NOW,
        "updated_at": NOW,
    }
    return WorkflowRunModel(**{**defaults, **overrides})


def _workflow_event_row(
    *, name: str, payload: dict[str, Any], step_index: int = 0
) -> Any:
    from app.infrastructure.db.models import WorkflowEvent as WorkflowEventModel

    return WorkflowEventModel(
        id="55555555-5555-5555-5555-555555555555",
        candidate_id=str(CANDIDATE_ID),
        workflow_id="33333333-3333-3333-3333-333333333333",
        step_index=step_index,
        name=name,
        status=STATUS_RUNNING,
        payload=payload,
        error=None,
        idempotency_key=None,
        occurred_at=NOW,
    )


def _store(session: Any, checkpoints: Any = None) -> Any:
    from app.workers.checkpoints import SqlWorkflowRunStore

    return SqlWorkflowRunStore(
        session,
        checkpoints=checkpoints or InMemorySessionCheckpointStore(),
        clock=FrozenClock(NOW),
    )


# ---------------------------------------------------------------------------
# The status vocabulary is the table's, not a list invented here
# ---------------------------------------------------------------------------


def test_status_vocabulary_matches_the_workflow_runs_check_constraint() -> None:
    from sqlalchemy import CheckConstraint

    from app.infrastructure.db.models import WorkflowRun as WorkflowRunModel

    declared = {
        str(constraint.sqltext)
        for constraint in WorkflowRunModel.__table__.constraints
        if isinstance(constraint, CheckConstraint)
    }
    assert declared == {
        "status IN ('PENDING','RUNNING','PAUSED','SUCCEEDED','FAILED','CANCELLED')"
    }
    assert set(WORKFLOW_RUN_STATUSES) == {
        "PENDING",
        "RUNNING",
        "PAUSED",
        "SUCCEEDED",
        "FAILED",
        "CANCELLED",
    }


# ---------------------------------------------------------------------------
# Pause records a position
# ---------------------------------------------------------------------------


async def test_a_paused_run_writes_its_position_through_the_checkpoint_store() -> None:
    checkpoints = InMemorySessionCheckpointStore()
    session = _RecordingSession(_workflow_run_row())
    store = _store(session, checkpoints)

    position = _checkpoint(
        step_index=2, phase=ExecutionPhase.PAUSED, url="https://ats.test/step-2"
    )
    await store.checkpoint("33333333-3333-3333-3333-333333333333", position)

    stored = await checkpoints.load(
        application_id=APPLICATION_ID, session_id=SESSION_ID
    )
    assert stored is not None
    assert stored.step_index == 2
    assert stored.url == "https://ats.test/step-2"
    assert stored.phase is ExecutionPhase.PAUSED


async def test_marking_a_run_paused_records_the_reason_and_the_status() -> None:
    row = _workflow_run_row()
    session = _RecordingSession(row)
    store = _store(session)

    await store.mark_paused(
        "33333333-3333-3333-3333-333333333333", reason="OTP_REQUIRED"
    )

    assert row.status == STATUS_PAUSED
    assert row.is_paused is True
    assert row.pause_reason == "OTP_REQUIRED"
    assert row.finished_at is None, (
        "a paused run is not finished; it has somewhere to resume"
    )


async def test_a_paused_run_adds_an_event_naming_the_reason() -> None:
    session = _RecordingSession(_workflow_run_row())
    store = _store(session)

    await store.mark_paused("33333333-3333-3333-3333-333333333333", reason="CAPTCHA")

    added = [item for item in session.added if type(item).__name__ == "WorkflowEvent"]
    assert [event.name for event in added] == [WorkflowEventName.PAUSED]
    assert added[0].payload["reason"] == "CAPTCHA"


# ---------------------------------------------------------------------------
# Resume restores the position, not the run
# ---------------------------------------------------------------------------


def test_the_resume_point_is_the_last_checkpoint_event_not_the_first() -> None:
    first = _checkpoint(
        step_index=0, phase=ExecutionPhase.OPENED, url="https://ats.test/step-0"
    )
    third = _checkpoint(
        step_index=3, phase=ExecutionPhase.FILLED, url="https://ats.test/step-3"
    )
    events = [
        {"name": CHECKPOINT_EVENT, "payload": first.to_payload()},
        {"name": "application.status_changed", "payload": {"event": "start_preparing"}},
        {"name": CHECKPOINT_EVENT, "payload": third.to_payload()},
    ]

    resumed = resume_point_from_events(events)

    assert resumed is not None
    assert resumed.step_index == 3
    assert resumed.url == "https://ats.test/step-3"


def test_a_run_with_no_checkpoint_event_has_nothing_to_resume_from() -> None:
    events = [{"name": "worker.attempt", "payload": {"attempt": 1}}]
    assert resume_point_from_events(events) is None


async def test_resuming_a_run_reads_the_position_back_from_the_checkpoint_column() -> (
    None
):
    """The event log is an index; the column the store writes is the truth."""
    checkpoints = InMemorySessionCheckpointStore()
    position = _checkpoint(
        step_index=1, phase=ExecutionPhase.FILLED, url="https://ats.test/step-1"
    )
    await checkpoints.save(position)
    session = _RecordingSession(
        _workflow_event_row(name=CHECKPOINT_EVENT, payload=position.to_payload())
    )
    store = _store(session, checkpoints)

    resumed = await store.resume_point("33333333-3333-3333-3333-333333333333")

    assert resumed is not None
    assert resumed == position
    assert session.parameters[0]["name_1"] == CHECKPOINT_EVENT


async def test_resuming_reports_nothing_when_the_checkpoint_column_was_purged() -> None:
    """Retention deletes the column; the run must then be unresumable, not wrong."""
    checkpoints = InMemorySessionCheckpointStore()
    position = _checkpoint(
        step_index=4, phase=ExecutionPhase.FILLED, url="https://ats.test/step-4"
    )
    session = _RecordingSession(
        _workflow_event_row(name=CHECKPOINT_EVENT, payload=position.to_payload())
    )
    store = _store(session, checkpoints)

    assert await store.resume_point("33333333-3333-3333-3333-333333333333") is None


async def test_a_corrupt_stored_checkpoint_refuses_to_resume_rather_than_guessing() -> (
    None
):
    broken = {"application_id": str(APPLICATION_ID)}
    session = _RecordingSession(
        _workflow_event_row(name=CHECKPOINT_EVENT, payload={"checkpoint": broken})
    )
    store = _store(session)

    with pytest.raises(PermanentError):
        await store.resume_point("33333333-3333-3333-3333-333333333333")


# ---------------------------------------------------------------------------
# A crashed worker's run is recoverable
# ---------------------------------------------------------------------------


async def test_a_crashed_workers_run_is_readable_after_the_process_is_gone() -> None:
    row = _workflow_run_row(status=STATUS_RUNNING, celery_task_id="celery-dead")
    session = _RecordingSession(row)
    store = _store(session)

    recovered = await store.get("33333333-3333-3333-3333-333333333333")

    assert recovered is not None
    assert recovered.status == STATUS_RUNNING
    assert recovered.kind == "application"
    assert recovered.celery_task_id == "celery-dead"
    assert str(recovered.application_id) == str(APPLICATION_ID)


async def test_the_runs_owning_an_application_are_listed_newest_first() -> None:
    older = _workflow_run_row(status=STATUS_SUCCEEDED)
    newer = _workflow_run_row(status=STATUS_RUNNING)
    session = _RecordingSession([older, newer])
    store = _store(session)

    found = await store.runs_for_application(APPLICATION_ID)

    assert [run.id for run in found] == [
        str(older.id),
        str(newer.id),
    ]
    assert "browser_sessions" not in session.sql
    assert "application_id" in session.sql


async def test_finishing_a_failed_run_records_the_code_and_never_the_message() -> None:
    row = _workflow_run_row()
    session = _RecordingSession(row)
    store = _store(session)

    await store.finish(
        "33333333-3333-3333-3333-333333333333",
        status=STATUS_FAILED,
        error_code="transient",
        payload={"attempt": 2},
    )

    assert row.status == STATUS_FAILED
    assert row.finished_at == NOW
    assert row.error == "transient", (
        "the taxonomy code, not a message that may carry a posting"
    )
    added = [item for item in session.added if type(item).__name__ == "WorkflowEvent"]
    assert added[0].payload == {"attempt": 2}


async def test_a_run_row_is_written_before_the_work_starts() -> None:
    """A crash mid-task must leave a row a sweeper can find; not a silent gap."""
    session = _RecordingSession()
    store = _store(session)

    run = await store.open(
        candidate_id=CANDIDATE_ID,
        kind="discovery",
        celery_task_id="celery-1",
    )

    added = [item for item in session.added if type(item).__name__ == "WorkflowRun"]
    assert len(added) == 1
    assert added[0].status == STATUS_RUNNING
    assert added[0].candidate_id == str(CANDIDATE_ID)
    assert added[0].kind == "discovery"
    assert str(run.id) == str(added[0].id)


async def test_the_sweeper_asks_only_for_runs_a_dead_worker_left_running() -> None:
    """`RUNNING` rows are exactly what a crashed worker leaves behind."""
    session = _RecordingSession([_workflow_run_row(status=STATUS_RUNNING)])
    store = _store(session)

    stranded = await store.stranded()

    assert [run.status for run in stranded] == [STATUS_RUNNING]
    assert "status = :" in session.sql
    assert session.parameters[0]["status_1"] == STATUS_RUNNING
