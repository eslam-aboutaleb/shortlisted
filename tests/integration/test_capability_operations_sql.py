"""Real PostgreSQL identity, restart, retention and cancellation concurrency."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.application.capabilities.external import ErrorCode, ToolError
from app.application.capabilities.operations import OperationService, OperationState
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.repositories.sql.capability_operations import SqlOperationStore

pytestmark = pytest.mark.integration


@pytest.fixture
async def operation_store(settings):
    engine = build_engine(settings)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield SqlOperationStore(sessions), sessions
    finally:
        await engine.dispose()


async def test_concurrent_requests_and_new_process_store_keep_one_identity(operation_store):
    store, sessions = operation_store
    principal = str(uuid4())
    service = OperationService(store)
    results = await asyncio.gather(
        *(service.start(principal, "search_jobs", "same", {"query": "Python"}) for _ in range(20))
    )
    assert len({record.id for record, _ in results}) == 1
    assert sum(not replayed for _, replayed in results) == 1
    first = results[0][0]
    restarted = OperationService(SqlOperationStore(sessions))
    again, replayed = await restarted.start(principal, "search_jobs", "same", {"query": "Python"})
    assert replayed and again.id == first.id
    with pytest.raises(ToolError) as conflict:
        await restarted.start(principal, "search_jobs", "same", {"query": "Go"})
    assert conflict.value.code is ErrorCode.CONFLICT
    with pytest.raises(ToolError) as foreign:
        await restarted.get(str(uuid4()), first.id)
    assert foreign.value.code is ErrorCode.NOT_FOUND


async def test_expired_terminal_key_renews_once_and_old_result_survives(operation_store):
    store, _ = operation_store
    principal = str(uuid4())
    now = datetime.now(UTC)
    service = OperationService(store, now=lambda: now)
    first, _ = await service.start(principal, "t", "k", {})
    await service.transition(principal, first.id, OperationState.RUNNING)
    await service.transition(principal, first.id, OperationState.SUCCEEDED, result={"jobs": 3})
    now += timedelta(days=2)
    results = await asyncio.gather(
        *(service.start(principal, "t", "k", {"new": True}) for _ in range(10))
    )
    assert len({r.id for r, _ in results}) == 1
    assert all(r.id != first.id for r, _ in results)
    assert sum(not replayed for _, replayed in results) == 1
    assert (await service.get(principal, first.id)).result == {"jobs": 3}


@pytest.mark.parametrize("uncertain", [False, True])
async def test_expired_active_or_uncertain_identity_is_never_repeated(operation_store, uncertain):
    store, _ = operation_store
    principal = str(uuid4())
    now = datetime.now(UTC)
    service = OperationService(store, now=lambda: now)
    first, _ = await service.start(principal, "t", "k", {})
    await service.transition(principal, first.id, OperationState.RUNNING)
    if uncertain:
        await service.transition(principal, first.id, OperationState.UNCERTAIN)
    now += timedelta(days=2)
    again, replayed = await service.start(principal, "t", "k", {})
    assert replayed and again.id == first.id


async def test_worker_cannot_overwrite_a_concurrent_cancellation(operation_store):
    store, _ = operation_store
    principal = str(uuid4())
    service = OperationService(store)
    first, _ = await service.start(principal, "t", "k", {})
    stale = await service.transition(principal, first.id, OperationState.RUNNING)
    cancelled = await service.cancel(principal, first.id)
    assert cancelled["stopped"] is False
    assert not await store.save(
        replace(stale, state=OperationState.SUCCEEDED, revision=stale.revision + 1),
        expected_revision=stale.revision,
    )
    assert (await service.get(principal, first.id)).cancel_requested is True
