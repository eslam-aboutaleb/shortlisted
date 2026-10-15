"""The retention sweep (spec §29, §44, §56).

The application engine stores a screenshot per browser step and a checkpoint per
transition, and leaves the purge to a scheduled job: a run can write hundreds of
page images and their lifetime was not bounded by anything. That is candidate
data, so "later" is not good enough — this is the job that bounds it.

**The predicate** is *terminal and older than the cutoff*. Terminal because a
run still in flight owns its screenshots: the next step and the review screen
both show them, and a purge that ran mid-application would delete what the
candidate is about to be asked about. Older-than because the window is what the
operator configured in `SecuritySettings.screenshot_retention_days`.

**`0` disables it.** Not "prunes everything" and not "keeps everything with a
zero window": nothing is selected, nothing is deleted, and the report says the
purge was off. That is the only reading of `0` an operator can act on.

**One mechanism.** Screenshot rows and their stored objects go through the
`Storage` port, so the local backend's ownership check still applies. Checkpoint
rows go through `CheckpointPurger`, whose only method is a delete — the
checkpoint *writes* remain the browser layer's `SessionCheckpointStore`, and
nothing here adds a second way to write one.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final, Protocol, cast, runtime_checkable

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import Settings
from app.domain.application.state_machine import TERMINAL_STATES
from app.domain.common.clock import Clock, SystemClock
from app.domain.common.ids import ApplicationId, CandidateId
from app.infrastructure.db.models import Application as ApplicationModel
from app.infrastructure.db.models import ApplicationScreenshot as ScreenshotModel
from app.infrastructure.db.models import BrowserSession as BrowserSessionModel
from app.infrastructure.queue.celery_app import celery_app
from app.workers.names import APPLICATIONS_QUEUE, RETENTION_TASK
from app.workers.runtime import WorkerRuntime, get_runtime

logger = logging.getLogger(__name__)

TASK_NAME = RETENTION_TASK
QUEUE = APPLICATIONS_QUEUE

#: The evidence keys that reference a stored object, so their objects are
#: deleted with the screenshot rows they point at.
_EVIDENCE_SCREENSHOT_KEYS: Final[tuple[str, ...]] = ("screenshot",)


@dataclass(frozen=True, slots=True)
class TerminalApplication:
    """One application the sweep may prune."""

    application_id: ApplicationId
    candidate_id: CandidateId
    status: str
    status_changed_at: datetime


@dataclass(frozen=True, slots=True)
class RetentionReport:
    """What one sweep did, and what it could not."""

    enabled: bool
    retention_days: int
    cutoff: datetime | None = None
    applications: int = 0
    objects_deleted: int = 0
    objects_missing: int = 0
    checkpoints_deleted: int = 0
    failed: int = 0

    def to_payload(self) -> dict[str, Any]:
        """The JSON body of a completed sweep.

        Counts and ids. Never an object id's contents and never a page.
        """
        return {
            "enabled": self.enabled,
            "retention_days": self.retention_days,
            "cutoff": self.cutoff.isoformat() if self.cutoff is not None else None,
            "applications": self.applications,
            "objects_deleted": self.objects_deleted,
            "objects_missing": self.objects_missing,
            "checkpoints_deleted": self.checkpoints_deleted,
            "failed": self.failed,
        }


#: The statuses a sweep may touch, from the state machine rather than a list
#: typed here — a status the machine added is a status this predicate knows.
TerminalStatuses: Final[frozenset[str]] = frozenset(status.value for status in TERMINAL_STATES)


def retention_cutoff(*, retention_days: int, now: datetime) -> datetime | None:
    """When the window opens, or `None` when retention is disabled."""
    if retention_days <= 0:
        return None
    return now - timedelta(days=retention_days)


def retention_days_from(settings: Settings) -> int:
    """The configured window. `0` is a valid value and means "off"."""
    return int(settings.security.screenshot_retention_days)


# ---------------------------------------------------------------------------
# Ports
# ---------------------------------------------------------------------------


@runtime_checkable
class RetentionSource(Protocol):
    """Which applications are prunable, what they hold, and how to forget them."""

    async def terminal_before(
        self, *, cutoff: datetime, statuses: frozenset[str]
    ) -> Sequence[TerminalApplication]:
        """Applications in a terminal status at or before the cutoff."""
        ...

    async def stored_objects(self, application: TerminalApplication) -> tuple[str, ...]:
        """Every stored object id this application owns."""
        ...

    async def forget(self, application: TerminalApplication) -> None:
        """Drop the application's own screenshot rows."""
        ...


@runtime_checkable
class ObjectStore(Protocol):
    """The `Storage` port, so the backend's own ownership check still applies."""

    async def delete(self, object_id: str, *, owner: CandidateId) -> None: ...


@runtime_checkable
class CheckpointPurger(Protocol):
    """Deletes an application's checkpoint rows.

    A separate verb from `SessionCheckpointStore` on purpose: the store owns
    writing a position, and a prune is not a write. Nothing here can create a
    checkpoint, so this cannot become a second checkpoint mechanism.
    """

    async def purge(self, *, application_id: ApplicationId, owner: CandidateId) -> int:
        """How many rows were removed."""
        ...


# ---------------------------------------------------------------------------
# The sweep
# ---------------------------------------------------------------------------


async def purge_retention(
    source: RetentionSource,
    storage: ObjectStore,
    checkpoints: CheckpointPurger,
    *,
    retention_days: int,
    clock: Clock | None = None,
    candidate_id: CandidateId | None = None,
) -> RetentionReport:
    """Prune every terminal application older than the window.

    One application's failure is counted and the sweep continues: a scheduled job
    that aborts on the first locked row is how a table grows without bound.
    """
    resolved = clock or SystemClock()
    now = resolved.now()
    cutoff = retention_cutoff(retention_days=retention_days, now=now)
    if cutoff is None:
        return RetentionReport(enabled=False, retention_days=retention_days)

    rows = await source.terminal_before(cutoff=cutoff, statuses=TerminalStatuses)
    selected = tuple(
        row for row in rows if candidate_id is None or row.candidate_id == candidate_id
    )
    deleted_objects = 0
    missing_objects = 0
    deleted_checkpoints = 0
    failed = 0
    for row in selected:
        try:
            deleted, missing = await _delete_objects(
                await source.stored_objects(row), storage, owner=row.candidate_id
            )
            deleted_objects += deleted
            missing_objects += missing
        except Exception:
            logger.warning(
                "retention could not delete the stored objects of application %s",
                row.application_id,
                exc_info=True,
            )
            failed += 1
        try:
            deleted_checkpoints += await checkpoints.purge(
                application_id=row.application_id, owner=row.candidate_id
            )
        except Exception:
            logger.warning(
                "retention could not purge the checkpoints of application %s",
                row.application_id,
                exc_info=True,
            )
            failed += 1
            continue
        try:
            await source.forget(row)
        except Exception:
            logger.warning(
                "retention could not drop the screenshot rows of application %s",
                row.application_id,
                exc_info=True,
            )
            failed += 1
    return RetentionReport(
        enabled=True,
        retention_days=retention_days,
        cutoff=cutoff,
        applications=len(selected),
        objects_deleted=deleted_objects,
        objects_missing=missing_objects,
        checkpoints_deleted=deleted_checkpoints,
        failed=failed,
    )


async def _delete_objects(
    objects: Sequence[str], storage: ObjectStore, *, owner: CandidateId
) -> tuple[int, int]:
    """Delete these objects; report how many went and how many were already gone.

    An object that is not there is not a failure. The row referencing it was
    deleted by an earlier sweep, or the operator cleared the storage directory,
    and either way the desired end state holds.
    """
    deleted = 0
    missing = 0
    for object_id in objects:
        try:
            await storage.delete(object_id, owner=owner)
        except FileNotFoundError:
            missing += 1
            continue
        deleted += 1
    return deleted, missing


# ---------------------------------------------------------------------------
# SQL adapters
# ---------------------------------------------------------------------------


def _changed_at(row: ApplicationModel) -> datetime:
    """When the application last moved. Falls back to creation, never to `now`.

    Defaulting a missing timestamp to the sweep time would put a row that predates
    the window into the window's first sweep without anyone having decided so.
    """
    return cast("datetime", row.status_changed_at or row.created_at)


class SqlRetentionSource:
    """The retention source over the caller's session."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def terminal_before(
        self, *, cutoff: datetime, statuses: frozenset[str]
    ) -> Sequence[TerminalApplication]:
        """Applications in a terminal status at or before the cutoff.

        Inclusive at the boundary: an application whose last change is exactly
        the cutoff is already outside the window, and pruning it on the day it
        falls out is the operator's expectation.
        """
        rows = (
            (
                await self._session.execute(
                    select(ApplicationModel).where(
                        ApplicationModel.status.in_(sorted(statuses)),
                        ApplicationModel.status_changed_at <= cutoff,
                    )
                )
            )
            .scalars()
            .all()
        )
        return tuple(
            TerminalApplication(
                application_id=ApplicationId(str(row.id)),
                candidate_id=CandidateId(str(row.candidate_id)),
                status=str(row.status),
                status_changed_at=_changed_at(row),
            )
            for row in rows
        )

    async def stored_objects(self, application: TerminalApplication) -> tuple[str, ...]:
        """The screenshot rows' objects, and the ones its evidence still cites.

        The evidence reference is included deliberately: leaving it behind would
        delete the object and keep a pointer to it, which is a dangling reference
        in a column an auditor reads.
        """
        rows = (
            (
                await self._session.execute(
                    select(ScreenshotModel.storage_object_id).where(
                        ScreenshotModel.application_id == application.application_id
                    )
                )
            )
            .scalars()
            .all()
        )
        application_row = (
            await self._session.execute(
                select(
                    ApplicationModel.failure_evidence, ApplicationModel.confirmation_evidence
                ).where(ApplicationModel.id == application.application_id)
            )
        ).one_or_none()
        found = {str(value) for value in rows if value}
        for evidence in application_row or ():
            if isinstance(evidence, dict):
                for key in _EVIDENCE_SCREENSHOT_KEYS:
                    value = evidence.get(key)
                    if isinstance(value, str) and value:
                        found.add(value)
        return tuple(sorted(found))

    async def forget(self, application: TerminalApplication) -> None:
        """Drop the application's own screenshot rows."""
        await self._session.execute(
            delete(ScreenshotModel).where(
                ScreenshotModel.application_id == application.application_id
            )
        )


class SqlCheckpointPurger:
    """Deletes an application's `browser_sessions` row, and only that."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def purge(
        self,
        *,
        application_id: ApplicationId,
        owner: CandidateId,  # noqa: ARG002
    ) -> int:
        """How many checkpoint rows were removed.

        `owner` is part of the port but not of the predicate: a `browser_sessions`
        row is keyed by its application, and an application belongs to exactly
        one candidate. The parameter is kept so a caller cannot pass a
        checkpoint purger that would delete somebody else's rows.
        """
        result = await self._session.execute(
            delete(BrowserSessionModel).where(
                BrowserSessionModel.application_id == application_id,
            )
        )
        return int(getattr(result, "rowcount", 0) or 0)


# ---------------------------------------------------------------------------
# The task
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RetentionDeps:
    """The collaborators the sweep uses."""

    uow_factory: Any
    storage_factory: Any
    settings: Settings
    clock: Clock

    @classmethod
    def of(cls, runtime: WorkerRuntime) -> RetentionDeps:
        """The production wiring, from the worker runtime."""
        from app.infrastructure.crypto.cipher import (
            AesGcmCipher,
            EnvMasterKeyProvider,
        )
        from app.infrastructure.storage.local import LocalStorage

        def storage_factory(settings: Settings) -> LocalStorage:
            # The cipher the API's `get_storage` builds: storage is
            # encrypted at rest with the deployment's master key, so a
            # worker handed the bare `LocalStorage` class cannot build
            # one - the dataclass requires both `root` and `cipher`.
            return LocalStorage(
                root=settings.storage.local_root,
                cipher=AesGcmCipher(EnvMasterKeyProvider(settings.security.master_key)),
            )

        return cls(
            uow_factory=runtime.uow_factory,
            storage_factory=storage_factory,
            settings=runtime.settings,
            clock=runtime.clock,
        )


async def sweep(deps: RetentionDeps) -> RetentionReport:
    """One sweep, in one transaction."""
    async with deps.uow_factory() as uow:
        session = uow.session
        storage = deps.storage_factory(deps.settings)
        report = await purge_retention(
            SqlRetentionSource(session),
            storage,
            SqlCheckpointPurger(session),
            retention_days=retention_days_from(deps.settings),
            clock=deps.clock,
        )
        await uow.commit()
    return report


def _purge_screenshots(_self: Any, _payload: Any = None) -> dict[str, Any]:
    """The Celery entry point. Fires on the same cron as the discovery tick."""
    return asyncio.run(sweep(RetentionDeps.of(get_runtime()))).to_payload()


#: The Celery task object. Typed by hand because `celery_app.task` is untyped and
#: `mypy --strict` refuses an untyped decorator.
purge_screenshots: Any = celery_app.task(bind=True, name=TASK_NAME, ignore_result=False)(
    _purge_screenshots
)


__all__ = [
    "QUEUE",
    "TASK_NAME",
    "CheckpointPurger",
    "ObjectStore",
    "RetentionDeps",
    "RetentionReport",
    "RetentionSource",
    "SqlCheckpointPurger",
    "SqlRetentionSource",
    "TerminalApplication",
    "TerminalStatuses",
    "purge_retention",
    "purge_screenshots",
    "retention_cutoff",
    "retention_days_from",
    "sweep",
]
