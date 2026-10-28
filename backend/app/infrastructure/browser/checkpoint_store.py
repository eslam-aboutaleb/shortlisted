"""The execution checkpoint store (spec §29, §31).

`browser_sessions.checkpoint` is the durable position of a
run: the step, the URL, the phase and the fields already
filled. The engine writes it after every phase and reads it
back on resume, so a crashed run continues from the page it
stopped on instead of replaying the form.

The SQL implementation keys the row by `application_id` and
derives the row's `candidate_id` from the application itself
- the checkpoint carries no principal, and the column is
not nullable, so the application is the only authority for
whose session this is. The in-memory implementation keeps
the payload in a dict, which is what a test double is for:
visible immediately, no transaction semantics to fake.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.application.interrupts import ExecutionCheckpoint
from app.domain.common.errors import PermanentError
from app.domain.common.ids import ApplicationId, SessionId
from app.infrastructure.db.models import (
    Application as ApplicationModel,
)
from app.infrastructure.db.models import ATSStepJournalRow
from app.infrastructure.db.models import (
    BrowserSession as BrowserSessionModel,
)


class SqlSessionCheckpointStore:
    """The `browser_sessions.checkpoint` column, as the port's shape."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def save(self, checkpoint: ExecutionCheckpoint) -> None:
        """Record a position, replacing the previous one."""
        payload = checkpoint.to_payload()
        candidate = await self._candidate_of(checkpoint.application_id)
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        await self._session.execute(
            insert(ATSStepJournalRow)
            .values(
                id=digest,
                candidate_id=candidate,
                application_id=uuid.UUID(str(checkpoint.application_id)),
                session_id=str(checkpoint.session_id),
                step_index=checkpoint.step_index,
                phase=checkpoint.phase.value,
                payload=payload,
            )
            .on_conflict_do_nothing(index_elements=["id"])
        )
        row = await self._row(checkpoint.application_id)
        if row is None:
            self._session.add(
                BrowserSessionModel(
                    id=uuid.uuid4(),
                    candidate_id=await self._candidate_of(checkpoint.application_id),
                    application_id=uuid.UUID(str(checkpoint.application_id)),
                    ats_name=checkpoint.ats_name,
                    target_host=checkpoint.host,
                    current_url=checkpoint.url,
                    current_step=checkpoint.step_index,
                    checkpoint=payload,
                    interrupt_reason=checkpoint.intervention_reason
                    if checkpoint.phase.value == "PAUSED"
                    else None,
                )
            )
            return
        row.ats_name = checkpoint.ats_name
        row.target_host = checkpoint.host
        row.current_url = checkpoint.url
        row.current_step = checkpoint.step_index
        row.checkpoint = payload
        row.interrupt_reason = (
            checkpoint.intervention_reason if checkpoint.phase.value == "PAUSED" else None
        )

    async def load(
        self,
        *,
        application_id: ApplicationId,
        session_id: SessionId,
    ) -> ExecutionCheckpoint | None:
        """The last recorded position, or None for a run that never started."""
        row = await self._row(application_id)
        if row is None or row.checkpoint is None:
            return None
        checkpoint = ExecutionCheckpoint.from_payload(row.checkpoint)
        if str(checkpoint.session_id) != str(session_id):
            return None
        return checkpoint

    async def _row(self, application_id: ApplicationId) -> BrowserSessionModel | None:
        return (
            await self._session.execute(
                select(BrowserSessionModel).where(
                    BrowserSessionModel.application_id == uuid.UUID(str(application_id))
                )
            )
        ).scalar_one_or_none()

    async def _candidate_of(self, application_id: ApplicationId) -> str:
        row = await self._session.get(ApplicationModel, uuid.UUID(str(application_id)))
        if row is None:
            raise PermanentError(
                "the application does not exist",
                details={"application_id": str(application_id)},
            )
        return row.candidate_id


class InMemorySessionCheckpointStore:
    """The checkpoint column, in memory.

    A dict keyed by `(application_id, session_id)`: visible
    the moment it is written, which is what the engine's
    save-then-load sequence within one transaction needs.
    """

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str], dict[str, Any]] = {}

    async def save(self, checkpoint: ExecutionCheckpoint) -> None:
        self._rows[(str(checkpoint.application_id), str(checkpoint.session_id))] = (
            checkpoint.to_payload()
        )

    async def load(
        self,
        *,
        application_id: ApplicationId,
        session_id: SessionId,
    ) -> ExecutionCheckpoint | None:
        payload = self._rows.get((str(application_id), str(session_id)))
        if payload is None:
            return None
        return ExecutionCheckpoint.from_payload(payload)


__all__ = ["InMemorySessionCheckpointStore", "SqlSessionCheckpointStore"]
