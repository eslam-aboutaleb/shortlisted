"""`SqlWorkflowEventStore` against the real schema: runs, idempotency and refusals."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.common.errors import PermanentError
from app.domain.common.ids import ApplicationId, CandidateId, JobId
from app.domain.ports import (
    ApplicationRecord,
    ApplicationStatus,
    DomainEvent,
    JobRecord,
    OperationMode,
)
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.events.store import (
    EVENT_LOG_KIND,
    InMemoryWorkflowEventStore,
    SqlWorkflowEventStore,
    idempotency_key_for,
)

pytestmark = pytest.mark.integration

AT = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)


def _event(candidate: CandidateId, name: str = "job.scored", **kw) -> DomainEvent:
    return DomainEvent(name=name, occurred_at=AT, candidate_id=candidate, **kw)


async def _stored_application(engine, candidate: CandidateId) -> ApplicationId:
    """A real job and application row, because a run may point at one by foreign key."""
    job = JobRecord(
        id=JobId(str(uuid.uuid4())),
        candidate_id=candidate,
        fingerprint=f"fp-{uuid.uuid4().hex}",
        source="greenhouse",
        external_id=uuid.uuid4().hex[:8],
        url="https://boards.example.test/jobs/1",
        apply_url="https://boards.example.test/jobs/1/apply",
        title="Engineer",
        company="Example",
        company_normalized="example",
        discovered_at=AT,
        description_text="Build things.",
        requirements=("Python",),
    )
    record = ApplicationRecord(
        id=ApplicationId(str(uuid.uuid4())),
        candidate_id=candidate,
        job_id=job.id,
        status=ApplicationStatus.READY_FOR_REVIEW,
        mode=OperationMode.REVIEW_AND_SUBMIT,
        idempotency_key=f"idem-{uuid.uuid4().hex[:8]}",
        attempt=1,
        submission_token=f"token-{uuid.uuid4().hex[:8]}",
        created_at=AT,
        updated_at=AT,
    )
    async with SqlAlchemyUnitOfWork(engine=engine) as uow:
        await uow.repositories.jobs.upsert(job)
        await uow.repositories.applications.create(record)
        await uow.commit()
    return record.id


async def _session(settings):
    engine = build_engine(settings)
    return engine, AsyncSession(engine, expire_on_commit=False)


async def test_a_run_is_opened_once_and_events_hang_from_it(settings):
    engine, session = await _session(settings)
    try:
        candidate = CandidateId(str(uuid.uuid4()))
        store = SqlWorkflowEventStore(session)
        first = await store.record(_event(candidate, payload={"score": 1}))
        second = await store.record(_event(candidate, "job.shortlisted", payload={"score": 2}))
        assert first.written and second.written
        assert first.workflow_id == second.workflow_id
        assert await store.run_for(candidate) == first.workflow_id
        events = await store.events_for(first.workflow_id)
        assert {e.name for e in events} == {"job.scored", "job.shortlisted"}
        await session.rollback()
    finally:
        await session.close()
        await engine.dispose()


async def test_replaying_an_event_writes_nothing_new(settings):
    engine, session = await _session(settings)
    try:
        candidate = CandidateId(str(uuid.uuid4()))
        store = SqlWorkflowEventStore(session)
        event = _event(candidate, payload={"b": 2, "a": 1}, trace_id="t-1")
        written = await store.record(event)
        replay = await store.record(event)
        assert written.written is True and written.event_id is not None
        assert replay.written is False
        assert replay.idempotency_key == written.idempotency_key
        assert len(await store.events_for(written.workflow_id)) == 1
        explicit = await store.record(event, idempotency_key="my-key", step_index=3)
        assert explicit.written and explicit.idempotency_key == "my-key"
        await session.rollback()
    finally:
        await session.close()
        await engine.dispose()


async def test_the_application_scoped_run_is_separate_and_reused(settings):
    engine, session = await _session(settings)
    try:
        candidate = CandidateId(str(uuid.uuid4()))
        store = SqlWorkflowEventStore(session)
        plain = await store.run_for(candidate)
        app_id = await _stored_application(engine, candidate)
        scoped = await store.run_for(candidate, application_id=app_id)
        assert scoped != plain
        assert await store.run_for(candidate, application_id=app_id) == scoped
        # A fresh store (new process) finds the same runs by query, not by cache.
        again = SqlWorkflowEventStore(session)
        assert await again.run_for(candidate) == plain
        recorded = await again.record(_event(candidate, application_id=app_id))
        assert recorded.workflow_id == scoped
        assert EVENT_LOG_KIND == "domain_event_log"
        await session.rollback()
    finally:
        await session.close()
        await engine.dispose()


async def test_an_explicit_run_must_exist_and_be_a_uuid(settings):
    engine, session = await _session(settings)
    try:
        candidate = CandidateId(str(uuid.uuid4()))
        store = SqlWorkflowEventStore(session)
        run = await store.run_for(candidate)
        fresh = SqlWorkflowEventStore(session)
        # Found by id in the database, then cached.
        ok = await fresh.record(_event(candidate), workflow_id=run)
        assert ok.workflow_id == run
        with pytest.raises(PermanentError, match="does not exist"):
            await fresh.record(_event(candidate), workflow_id=str(uuid.uuid4()))
        with pytest.raises(PermanentError, match="not a uuid"):
            await fresh.record(_event(candidate), workflow_id="nope")
        await session.rollback()
    finally:
        await session.close()
        await engine.dispose()


def test_the_idempotency_key_is_stable_and_sensitive_to_the_event():
    candidate = CandidateId(str(uuid.uuid4()))
    a = _event(candidate, payload={"x": 1, "y": 2})
    b = _event(candidate, payload={"y": 2, "x": 1})
    c = _event(candidate, payload={"x": 1, "y": 3})
    assert idempotency_key_for(a) == idempotency_key_for(b)
    assert idempotency_key_for(a) != idempotency_key_for(c)
    assert len(idempotency_key_for(_event(candidate))) == 40


async def test_the_in_memory_store_has_the_same_verbs():
    candidate = CandidateId(str(uuid.uuid4()))
    store = InMemoryWorkflowEventStore()
    first = await store.record(_event(candidate))
    replay = await store.record(_event(candidate))
    other = await store.record(_event(candidate, "x.y"), workflow_id="run-9", step_index=2)
    assert first.written and not replay.written
    assert other.workflow_id == "run-9"
    assert len(await store.events_for(first.workflow_id)) == 1
