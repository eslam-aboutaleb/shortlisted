"""Restart and cross-worker invariants against PostgreSQL."""

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.application.application.interrupts import ExecutionCheckpoint, ExecutionPhase
from app.domain.common.errors import NeedsUserActionError
from app.domain.common.ids import ApplicationId, SessionId
from app.infrastructure.browser.checkpoint_store import SqlSessionCheckpointStore
from app.infrastructure.browser.execution_lease import SqlBrowserExecutionLease
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.models import Application, ATSStepJournalRow, Job

pytestmark = pytest.mark.integration


async def test_two_workers_and_restart_keep_exclusive_ownership_and_actual_fields(
    settings,
):
    engine = build_engine(settings)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    candidate, application, job = str(uuid4()), uuid4(), uuid4()
    try:
        async with sessions.begin() as session:
            session.add(
                Job(
                    id=job,
                    candidate_id=candidate,
                    fingerprint=str(job),
                    source="fixture",
                    external_id=str(job),
                    url="https://fixture.test",
                    title="Engineer",
                    company="Fixture",
                    company_normalized="fixture",
                    description_text="Fixture",
                )
            )
            await session.flush()
            session.add(
                Application(
                    id=application,
                    candidate_id=candidate,
                    job_id=job,
                    idempotency_key=str(application),
                )
            )
        lease = SqlBrowserExecutionLease(engine)
        results = await asyncio.gather(
            lease.acquire(str(application), candidate, "worker-one"),
            lease.acquire(str(application), candidate, "worker-two"),
            return_exceptions=True,
        )
        assert sum(isinstance(result, NeedsUserActionError) for result in results) == 1
        owner = "worker-one" if results[0] is True else "worker-two"
        await lease.release(str(application), "foreign-candidate", owner)
        with pytest.raises(NeedsUserActionError):
            await lease.acquire(str(application), candidate, "third-worker")
        checkpoint = ExecutionCheckpoint(
            application_id=ApplicationId(str(application)),
            session_id=SessionId(str(uuid4())),
            step_index=0,
            url="https://fixture.test/form",
            phase=ExecutionPhase.FILLED,
            ats_name="fixture",
            occurred_at=datetime.now(UTC),
            filled_field_ids=("second",),
            field_journal=(
                {"field_id": "second", "filled": True, "origin": "USER_PROVIDED"},
            ),
        )
        async with sessions.begin() as session:
            store = SqlSessionCheckpointStore(session)
            await store.save(checkpoint)
            await session.flush()
            await store.save(checkpoint)
        # A new store/session has no process-local progress to invent.
        async with sessions.begin() as session:
            loaded = await SqlSessionCheckpointStore(session).load(
                application_id=checkpoint.application_id,
                session_id=checkpoint.session_id,
            )
            assert loaded.filled_field_ids == ("second",)
            assert loaded.field_journal == checkpoint.field_journal
            rows = (
                await session.scalars(
                    select(ATSStepJournalRow).where(
                        ATSStepJournalRow.application_id == application,
                    )
                )
            ).all()
            assert len(rows) == 1
        await lease.release(str(application), candidate, owner)
        assert await lease.acquire(str(application), candidate, "recovered-worker")
    finally:
        await engine.dispose()
