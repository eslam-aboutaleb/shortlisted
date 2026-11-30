"""Unit tests: retention is a scheduled prune with an exact predicate.

Screenshots and checkpoints are candidate data. A browser run stores a page image
per step, and an unbounded table of them is a privacy problem, not a housekeeping
one — so the storage layer writes them and the purge lives here.

What the tests pin down:

* the window is `SecuritySettings.screenshot_retention_days`, read through the
  settings rather than a literal, and `0` disables the purge outright — nothing
  is selected, nothing is deleted;
* the predicate is *terminal and older than the cutoff*. A run still in flight
  owns its screenshots, however old its application is, because the next step
  still has to show the candidate what was captured;
* deletion goes through the `Storage` port and through the checkpoint store, so
  the local backend's ownership check still applies and a second mechanism
  cannot creep in;
* one application's failure is counted and the sweep continues, because a
  scheduled job that aborts halfway is how a table grows without bound.

The SQL side is asserted through a recording session: the statements and their
bound parameters are checked, so "terminal and older" is a property of the query
and not only of the fake that reads it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.config.settings import load_settings
from app.domain.application.state_machine import TERMINAL_STATES, ApplicationStatus
from app.domain.common.clock import FrozenClock
from app.domain.common.errors import TransientError
from app.domain.common.ids import ApplicationId, CandidateId
from app.workers.retention import (
    TerminalStatuses,
    purge_retention,
    retention_cutoff,
)

LLM_MODELS: dict[str, str] = {
    "extraction": "test/extraction",
    "classification": "test/classification",
    "embeddings": "test/embeddings",
    "job_matching": "test/matching",
    "answer_generation": "test/answers",
    "validation": "test/validation",
}

NOW = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)
CANDIDATE = CandidateId("candidate-1")
APPLICATION = ApplicationId("11111111-1111-1111-1111-111111111111")
OTHER_APPLICATION = ApplicationId("22222222-2222-2222-2222-222222222222")

pytestmark = pytest.mark.unit


def _settings(**overrides: Any) -> Any:
    return load_settings(_env_file=None, llm={"models": LLM_MODELS}, **overrides)


@dataclass(frozen=True, slots=True)
class _Candidate:
    application_id: ApplicationId
    candidate_id: CandidateId
    status: str
    status_changed_at: datetime


@dataclass
class FakeSource:
    """A retention source that returns whatever a test puts in it."""

    terminal: list[Any] = field(default_factory=list)
    objects: dict[str, Any] = field(default_factory=dict)
    forgotten: list[str] = field(default_factory=list)
    cutoffs: list[datetime | None] = field(default_factory=list)
    fail_on: set[str] = field(default_factory=set)

    async def terminal_before(self, *, cutoff: datetime, statuses: frozenset[str]) -> list[Any]:
        self.cutoffs.append(cutoff)
        return [
            row
            for row in self.terminal
            if row.status in statuses and row.status_changed_at <= cutoff
        ]

    async def stored_objects(self, row: Any) -> tuple[str, ...]:
        return tuple(self.objects.get(str(row.application_id), ()))

    async def forget(self, row: Any) -> None:
        if str(row.application_id) in self.fail_on:
            raise TransientError("the screenshot rows are locked")
        self.forgotten.append(str(row.application_id))


@dataclass
class FakeStorage:
    """The `Storage` port, recording every delete and its owner."""

    deleted: list[tuple[str, str]] = field(default_factory=list)
    missing: set[str] = field(default_factory=set)

    async def delete(self, object_id: str, *, owner: CandidateId) -> None:
        if object_id in self.missing:
            raise FileNotFoundError(object_id)
        self.deleted.append((object_id, str(owner)))


@dataclass
class FakeCheckpoints:
    purged: list[str] = field(default_factory=list)

    async def purge(self, *, application_id: ApplicationId, owner: CandidateId) -> int:
        self.purged.append(str(application_id))
        return 1


def _row(
    *,
    application_id: ApplicationId = APPLICATION,
    status: str = "SUBMITTED",
    age_days: int = 90,
) -> _Candidate:
    return _Candidate(
        application_id=application_id,
        candidate_id=CANDIDATE,
        status=status,
        status_changed_at=NOW - timedelta(days=age_days),
    )


# ---------------------------------------------------------------------------
# The window
# ---------------------------------------------------------------------------


def test_the_window_is_the_configured_number_of_days_before_now() -> None:
    assert retention_cutoff(retention_days=30, now=NOW) == NOW - timedelta(days=30)


def test_zero_days_disables_the_purge_and_yields_no_cutoff() -> None:
    assert retention_cutoff(retention_days=0, now=NOW) is None


def test_the_window_comes_from_settings_not_from_a_literal() -> None:
    from app.workers.retention import retention_days_from

    assert retention_days_from(_settings(security={"screenshot_retention_days": 0})) == 0
    assert retention_days_from(_settings(security={"screenshot_retention_days": 7})) == 7


async def test_a_zero_window_selects_nothing_and_deletes_nothing() -> None:
    source, storage, checkpoints = FakeSource([_row()]), FakeStorage(), FakeCheckpoints()

    report = await purge_retention(
        source,
        storage,
        checkpoints,
        retention_days=0,
        clock=FrozenClock(NOW),
    )

    assert report.enabled is False
    assert source.cutoffs == [], "a disabled purge must not even ask the database"
    assert storage.deleted == []
    assert checkpoints.purged == []
    assert report.applications == 0


# ---------------------------------------------------------------------------
# The predicate
# ---------------------------------------------------------------------------


async def test_a_terminal_application_older_than_the_window_is_pruned() -> None:
    source = FakeSource([_row(status="SUBMITTED", age_days=90)])
    storage, checkpoints = FakeStorage(), FakeCheckpoints()
    source.objects[str(APPLICATION)] = ("shot-1", "shot-2")

    report = await purge_retention(
        source, storage, checkpoints, retention_days=30, clock=FrozenClock(NOW)
    )

    assert report.enabled is True
    assert report.applications == 1
    assert storage.deleted == [("shot-1", str(CANDIDATE)), ("shot-2", str(CANDIDATE))]
    assert checkpoints.purged == [str(APPLICATION)]
    assert source.forgotten == [str(APPLICATION)]
    assert report.objects_deleted == 2
    assert report.checkpoints_deleted == 1


async def test_a_terminal_application_inside_the_window_is_left_alone() -> None:
    source = FakeSource([_row(status="SUBMITTED", age_days=3)])
    storage, checkpoints = FakeStorage(), FakeCheckpoints()

    report = await purge_retention(
        source, storage, checkpoints, retention_days=30, clock=FrozenClock(NOW)
    )

    assert report.applications == 0
    assert storage.deleted == []
    assert source.forgotten == []


async def test_an_application_still_in_flight_is_never_pruned_however_old() -> None:
    for status in ("PLANNING", "PREPARING", "SUBMITTING", "READY_FOR_REVIEW", "VALIDATING"):
        source = FakeSource([_row(status=status, age_days=4000)])
        storage, checkpoints = FakeStorage(), FakeCheckpoints()

        report = await purge_retention(
            source, storage, checkpoints, retention_days=1, clock=FrozenClock(NOW)
        )

        assert report.applications == 0, status
        assert storage.deleted == [], status


def test_every_terminal_status_the_state_machine_defines_is_in_the_predicate() -> None:
    assert TerminalStatuses == frozenset(status.value for status in TERMINAL_STATES)
    assert "SUBMITTED" in TerminalStatuses
    assert "REJECTED" in TerminalStatuses
    assert "DUPLICATE" in TerminalStatuses
    assert "PREPARING" not in TerminalStatuses
    assert ApplicationStatus.SUBMITTED.value in TerminalStatuses


async def test_the_boundary_is_inclusive_at_the_cutoff() -> None:
    row = _row(status="SUBMITTED", age_days=30)
    source = FakeSource([row])
    storage, checkpoints = FakeStorage(), FakeCheckpoints()

    report = await purge_retention(
        source, storage, checkpoints, retention_days=30, clock=FrozenClock(NOW)
    )

    assert row.status_changed_at == NOW - timedelta(days=30)
    assert report.applications == 1, "exactly at the cutoff is already prunable"


# ---------------------------------------------------------------------------
# Through which port
# ---------------------------------------------------------------------------


async def test_storage_objects_go_through_the_storage_port_with_their_owner() -> None:
    """Ownership is the storage adapter's check; bypassing it bypasses the check."""
    source = FakeSource([_row(application_id=OTHER_APPLICATION)])
    storage, checkpoints = FakeStorage(), FakeCheckpoints()
    source.objects[str(OTHER_APPLICATION)] = ("shot-9",)

    await purge_retention(source, storage, checkpoints, retention_days=1, clock=FrozenClock(NOW))

    assert storage.deleted == [("shot-9", str(CANDIDATE))]


async def test_an_object_that_is_already_gone_is_counted_not_raised() -> None:
    source = FakeSource([_row()])
    storage = FakeStorage(missing={"shot-gone"})
    checkpoints = FakeCheckpoints()
    source.objects[str(APPLICATION)] = ("shot-gone", "shot-here")

    report = await purge_retention(
        source, storage, checkpoints, retention_days=1, clock=FrozenClock(NOW)
    )

    assert report.objects_deleted == 1
    assert report.objects_missing == 1


async def test_a_failure_pruning_one_application_does_not_abort_the_sweep() -> None:
    source = FakeSource(
        [_row(application_id=APPLICATION), _row(application_id=OTHER_APPLICATION)],
        fail_on={str(APPLICATION)},
    )
    storage, checkpoints = FakeStorage(), FakeCheckpoints()

    report = await purge_retention(
        source, storage, checkpoints, retention_days=1, clock=FrozenClock(NOW)
    )

    assert report.applications == 2
    assert report.failed == 1
    assert source.forgotten == [str(OTHER_APPLICATION)]
    assert checkpoints.purged == [str(APPLICATION), str(OTHER_APPLICATION)]


async def test_an_application_with_no_stored_objects_still_loses_its_checkpoints() -> None:
    source = FakeSource([_row()])
    storage, checkpoints = FakeStorage(), FakeCheckpoints()

    report = await purge_retention(
        source, storage, checkpoints, retention_days=1, clock=FrozenClock(NOW)
    )

    assert storage.deleted == []
    assert report.checkpoints_deleted == 1


class _BrokenSource(FakeSource):
    async def stored_objects(self, row: Any) -> tuple[str, ...]:
        raise TransientError("the object listing is unavailable")


class _BrokenCheckpoints(FakeCheckpoints):
    async def purge(self, *, application_id: ApplicationId, owner: CandidateId) -> int:
        raise TransientError("the checkpoint row is locked")


async def test_objects_that_cannot_be_listed_count_as_a_failure_but_the_sweep_goes_on() -> None:
    source = _BrokenSource([_row()])
    checkpoints = FakeCheckpoints()

    report = await purge_retention(
        source, FakeStorage(), checkpoints, retention_days=1, clock=FrozenClock(NOW)
    )

    assert report.failed == 1
    assert checkpoints.purged == [str(APPLICATION)]


async def test_checkpoints_that_cannot_be_purged_keep_the_screenshot_rows_for_the_next_sweep() -> (
    None
):
    source = FakeSource([_row()])

    report = await purge_retention(
        source, FakeStorage(), _BrokenCheckpoints(), retention_days=1, clock=FrozenClock(NOW)
    )

    assert report.failed == 1
    assert source.forgotten == []


async def test_a_sweep_for_one_candidate_leaves_everyone_elses_applications_alone() -> None:
    other = _Candidate(
        application_id=OTHER_APPLICATION,
        candidate_id=CandidateId("someone-else"),
        status="SUBMITTED",
        status_changed_at=NOW - timedelta(days=90),
    )
    source = FakeSource([_row(), other])

    report = await purge_retention(
        source,
        FakeStorage(),
        FakeCheckpoints(),
        retention_days=1,
        clock=FrozenClock(NOW),
        candidate_id=CANDIDATE,
    )

    assert report.applications == 1
    assert source.forgotten == [str(APPLICATION)]


# ---------------------------------------------------------------------------
# The SQL predicate
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _One:
    """One result row, marked so the fake knows which accessor will read it."""

    value: Any


class _Result:
    def __init__(self, rows: Any) -> None:
        if rows is None:
            self._rows: list[Any] = []
        elif isinstance(rows, list):
            self._rows = list(rows)
        else:
            self._rows = [rows]

    def scalars(self) -> _Result:
        return self

    def one_or_none(self) -> Any:
        found = self._rows[0] if self._rows else None
        return found.value if isinstance(found, _One) else found

    def all(self) -> list[Any]:
        return [row.value for row in self._rows if isinstance(row, _One)] + [
            row for row in self._rows if not isinstance(row, _One)
        ]

    def scalar_one_or_none(self) -> Any:
        return self._rows[0] if self._rows else None


class _RecordingSession:
    def __init__(self, *results: Any) -> None:
        self.results = list(results)
        self.statements: list[str] = []
        self.parameters: list[dict[str, Any]] = []
        self.executed: list[dict[str, Any]] = []
        self.added: list[Any] = []

    async def execute(self, statement: Any, **kwargs: Any) -> _Result:
        del kwargs
        self.statements.append(str(statement))
        bound = {
            key: value
            for key, value in statement.compile().params.items()
            if not key.startswith("__")
        }
        self.parameters.append(bound)
        self.executed.append(bound)
        return _Result(self.results.pop(0) if self.results else None)

    def add(self, instance: Any) -> None:
        self.added.append(instance)


async def test_the_source_selects_terminal_applications_at_or_before_the_cutoff() -> None:
    from app.infrastructure.db.models import Application as ApplicationModel
    from app.workers.retention import SqlRetentionSource

    session = _RecordingSession()
    source = SqlRetentionSource(session)

    await source.terminal_before(cutoff=NOW - timedelta(days=30), statuses=TerminalStatuses)

    sql = session.statements[0]
    assert "applications.status IN" in sql
    assert "applications.status_changed_at <=" in sql
    bound = session.executed[0]
    assert set(bound["status_1"]) == set(TerminalStatuses)
    assert bound["status_changed_at_1"] == NOW - timedelta(days=30)
    assert ApplicationModel.__tablename__ == "applications"


async def test_the_source_deletes_the_screenshot_rows_and_the_checkpoint_row() -> None:
    from app.workers.retention import SqlCheckpointPurger, SqlRetentionSource

    session = _RecordingSession(["shot-1"], _One((None, None)))
    source = SqlRetentionSource(session)

    stored = await source.stored_objects(_row())

    assert tuple(stored) == ("shot-1",)
    assert "application_screenshots" in session.statements[0]

    purger = SqlCheckpointPurger(session)
    assert await purger.purge(application_id=APPLICATION, owner=CANDIDATE) == 0
    assert "DELETE FROM browser_sessions" in session.statements[-1]
    assert session.executed[-1]["application_id_1"] == str(APPLICATION)


async def test_the_source_keeps_the_evidence_jsonb_the_purge_does_not_delete() -> None:
    """The screenshot object is removed; the error text stays as the audit record."""
    from app.infrastructure.db.models import Application as ApplicationModel
    from app.workers.retention import SqlRetentionSource

    row = ApplicationModel(
        id=APPLICATION,
        candidate_id=str(CANDIDATE),
        job_id="33333333-3333-3333-3333-333333333333",
        status="FAILED",
        status_changed_at=NOW,
        failure_evidence={"error": "the form rejected the answer", "screenshot": "shot-1"},
    )
    session = _RecordingSession([], _One((row.failure_evidence, row.confirmation_evidence)))
    source = SqlRetentionSource(session)

    stored = await source.stored_objects(_row(status="FAILED"))

    assert "shot-1" in tuple(stored), (
        "the evidence's own reference is collected, so its object is deleted too"
    )


def test_the_sweep_runs_on_a_queue_a_worker_actually_consumes() -> None:
    from app.config.settings import QueueConcurrency
    from app.infrastructure.queue.celery_app import celery_app
    from app.workers.retention import QUEUE, TASK_NAME, purge_screenshots

    assert QUEUE in QueueConcurrency.model_fields, (
        "`make dev-worker` starts the queues QueueConcurrency names, and nothing else"
    )
    assert celery_app.conf.task_routes[f"app.workers.{QUEUE}.*"] == {"queue": QUEUE}
    assert purge_screenshots.name == TASK_NAME


def test_beat_schedules_the_sweep_on_the_configured_cron() -> None:
    from celery.schedules import crontab

    from app.infrastructure.queue.celery_app import create_celery_app
    from app.workers.retention import TASK_NAME

    app = create_celery_app(_settings(queue={"discovery_cron": "0 4 * * *"}))
    entries = app.conf.beat_schedule
    assert entries["scheduled-discovery"]["task"].startswith("app.workers.discovery.")
    assert entries["retention-purge"]["task"] == TASK_NAME
    assert entries["retention-purge"]["schedule"] == crontab.from_string("0 4 * * *")
