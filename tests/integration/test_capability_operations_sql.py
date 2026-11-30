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


async def test_queued_commands_survive_restart_and_concurrent_delivery_claims_once(operation_store):
    store, sessions = operation_store
    principal = str(uuid4())
    service = OperationService(store)
    tool = f"fixture_search_{uuid4().hex}"
    command = {"query": "Python", "criteria": {"remote": True}}
    accepted, _ = await service.start(principal, tool, "durable", command)
    command["criteria"]["remote"] = False
    restarted = SqlOperationStore(sessions)
    claims = await asyncio.gather(
        *(
            restarted.claim_next(tools=(tool,), now=datetime.now(UTC), lease_seconds=30)
            for _ in range(15)
        )
    )
    claimed = [record for record in claims if record is not None]
    assert len(claimed) == 1 and claimed[0].id == accepted.id
    assert claimed[0].arguments == {"query": "Python", "criteria": {"remote": True}}
    assert "arguments" not in claimed[0].view()
    assert claimed[0].state is OperationState.RUNNING


async def test_expired_worker_claim_requires_reconciliation_and_never_replays_effect(
    operation_store,
):
    store, _ = operation_store
    principal = str(uuid4())
    tool = f"fixture_effect_{uuid4().hex}"
    service = OperationService(store)
    accepted, _ = await service.start(principal, tool, "k", {"job_id": "owned"})
    now = datetime.now(UTC)
    claimed = await store.claim_next(tools=(tool,), now=now, lease_seconds=1)
    assert claimed is not None and claimed.id == accepted.id
    assert await store.recover_expired(now=now + timedelta(seconds=2)) >= 1
    assert await store.claim_next(tools=(tool,), now=now + timedelta(seconds=3)) is None
    recovered = await service.get(principal, accepted.id)
    assert recovered.state is OperationState.UNCERTAIN
    assert (await service.cancel(principal, accepted.id))["stopped"] is False
    assert not await store.save(
        replace(claimed, state=OperationState.SUCCEEDED),
        expected_revision=claimed.revision,
    )
    replay, replayed = await service.start(principal, tool, "k", {"job_id": "owned"})
    assert replayed and replay.id == accepted.id


async def test_unregistered_worker_tools_are_never_claimed(operation_store):
    store, _ = operation_store
    principal = str(uuid4())
    accepted, _ = await OperationService(store).start(principal, "unregistered_fixture", "k", {})
    assert await store.claim_next(tools=("different_fixture",), now=datetime.now(UTC)) is None
    assert (await store.get(principal, accepted.id)).state is OperationState.QUEUED


async def test_runner_disconnect_restart_duplicate_delivery_and_saved_checkpoint(operation_store):
    from app.application.capabilities.delivery import OperationRunner

    store, sessions = operation_store
    principal, tool = str(uuid4()), f"delivery_{uuid4().hex}"
    accepted, _ = await OperationService(store).start(principal, tool, "k", {})
    calls = []

    async def handler(context):
        calls.append(context.record.id)
        await context.checkpoint({"run_key": context.record.id, "phase": "saved"})
        return {"run_key": context.record.id, "jobs": []}

    # No request process or enqueue acknowledgement is required after SQL acceptance.
    restarted = SqlOperationStore(sessions)
    runners = [OperationRunner(restarted, {tool: handler}) for _ in range(8)]
    await asyncio.gather(*(runner.run_once() for runner in runners))
    assert calls == [accepted.id]
    completed = await OperationService(restarted).get(principal, accepted.id)
    assert completed.state is OperationState.SUCCEEDED
    assert completed.result["run_key"] == accepted.id
    assert not await runners[0].run_once()


async def test_runner_provider_failure_is_uncertain_and_does_not_echo_exception(operation_store):
    from app.application.capabilities.delivery import OperationRunner

    store, _ = operation_store
    principal, tool = str(uuid4()), f"delivery_{uuid4().hex}"
    accepted, _ = await OperationService(store).start(principal, tool, "k", {})

    async def handler(context):
        await context.checkpoint({"run_key": context.record.id, "phase": "provider_started"})
        raise RuntimeError("private-provider-token")

    runner = OperationRunner(store, {tool: handler})
    assert await runner.run_once()
    result = await OperationService(store).get(principal, accepted.id)
    assert result.state is OperationState.UNCERTAIN
    assert "private-provider-token" not in str(result.view())
    assert result.result["phase"] == "provider_started"
    assert not await runner.run_once()


async def test_recent_operations_are_newest_first_and_scoped_to_the_principal(operation_store):
    store, _ = operation_store
    me, other = str(uuid4()), str(uuid4())
    service = OperationService(store)
    for index in range(3):
        await service.start(me, "search_jobs", f"recent-{index}", {"n": index})
    await service.start(other, "search_jobs", "recent-x", {})
    rows = await service.recent(me, limit=2)
    assert len(rows) == 2
    assert rows[0]["created_at"] >= rows[1]["created_at"]
    assert len(await service.recent(me)) == 3
    assert len(await service.recent(other)) == 1
