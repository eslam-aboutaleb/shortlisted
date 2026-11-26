"""Phase 0: real SQL ownership, checkpoints, and worker claim races.

No container or external provider is needed when the test PostgreSQL URL is set.
The processor fixture creates durable application rows using the existing
idempotency key; it never claims to exercise an employer/browser submission.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.domain.assistant.thread import AssistantThread, ThreadMessage, ToolCallRecord
from app.domain.automation.batch import (
    BatchItemStatus,
    BatchRunId,
    BatchRunItemRecord,
    BatchRunRecord,
    BatchRunStatus,
)
from app.domain.automation.policy import AutoApplyMode
from app.domain.common.ids import ApplicationId, CandidateId, JobId
from app.domain.connections.capability import (
    ConnectionCapability,
    ConnectionStatus,
    ServiceType,
)
from app.domain.ports import (
    ApplicationRecord,
    ApplicationStatus,
    JobRecord,
    OperationMode,
    Principal,
)
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.routers import assistant, connections
from app.interfaces.api.routers.deps import get_principal
from app.workers.batch import execute_batch

pytestmark = pytest.mark.integration
BACKEND = Path(__file__).resolve().parents[2] / "backend"


def alembic(target: str, dsn: str):
    return subprocess.run(
        [sys.executable, "-m", "alembic", *target.split()],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        timeout=60,
        env={
            **os.environ,
            "APP_ENVIRONMENT": "test",
            "APP_DATABASE__URL": dsn,
            "APP_DATABASE__SYNC_URL": dsn.replace("+asyncpg", "+psycopg"),
        },
    )


@pytest.fixture(scope="module")
def migrated_database(settings):
    result = alembic("upgrade head", settings.database.url)
    assert result.returncode == 0, result.stderr[-3000:]
    return settings.database.url


@pytest.fixture
async def engine(migrated_database):
    engine = create_async_engine(migrated_database, poolclass=NullPool)
    yield engine
    await engine.dispose()


@pytest.fixture
async def batch(engine):
    owner = CandidateId(f"baseline-{uuid.uuid4()}")
    now = datetime.now(UTC)
    jobs = tuple(JobId(str(uuid.uuid4())) for _ in range(2))
    run = BatchRunRecord(
        id=BatchRunId(str(uuid.uuid4())),
        candidate_id=owner,
        mode=AutoApplyMode.PREPARE_ONLY,
        job_ids=jobs,
        idempotency_key=str(uuid.uuid4()),
        status=BatchRunStatus.QUEUED,
        policy_id=None,
        total=2,
        succeeded=0,
        failed=0,
        skipped=0,
        uncertain=0,
        created_at=now,
        started_at=None,
        finished_at=None,
    )

    def factory():
        return SqlAlchemyUnitOfWork(engine=engine)

    async with factory() as uow:
        for job_id in jobs:
            await uow.repositories.jobs.add(
                JobRecord(
                    id=job_id,
                    candidate_id=owner,
                    fingerprint=str(uuid.uuid4()),
                    source="fixture",
                    external_id=str(job_id),
                    url="https://employer.test/job",
                    apply_url="https://employer.test/job",
                    title="Engineer",
                    company="Fixture",
                    company_normalized="fixture",
                    discovered_at=now,
                )
            )
        await uow.repositories.batch_runs.create(run)
        for job_id in jobs:
            await uow.repositories.batch_runs.create_item(
                BatchRunItemRecord(
                    id=str(uuid.uuid4()),
                    batch_run_id=run.id,
                    candidate_id=owner,
                    job_id=job_id,
                    status=BatchItemStatus.QUEUED,
                    application_id=None,
                    attempt=0,
                    policy_version=1,
                    error_detail=None,
                    created_at=now,
                    updated_at=now,
                )
            )
        await uow.commit()
    return run, factory


async def store_preparation(item, factory):
    key = f"baseline:{item.batch_run_id}:{item.job_id}"
    async with factory() as uow:
        record = await uow.repositories.applications.get_by_idempotency_key(
            candidate_id=item.candidate_id, idempotency_key=key
        )
        if record is None:
            now = datetime.now(UTC)
            record = ApplicationRecord(
                id=ApplicationId(str(uuid.uuid4())),
                candidate_id=item.candidate_id,
                job_id=item.job_id,
                status=ApplicationStatus.DISCOVERED,
                mode=OperationMode.PREPARE_ONLY,
                idempotency_key=key,
                attempt=1,
                submission_token=str(uuid.uuid4()),
                created_at=now,
                updated_at=now,
            )
            await uow.repositories.applications.create(record)
            await uow.commit()
        return str(record.id)


async def test_duplicate_delivery_uses_postgres_claim_and_never_counts_preparation_as_submission(
    batch,
):
    run, factory = batch
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def prepare(item):
        calls.append(item.job_id)
        entered.set()
        await release.wait()
        return await store_preparation(item, factory)

    task = asyncio.create_task(
        execute_batch(
            batch_run_id=run.id,
            candidate_id=run.candidate_id,
            uow_factory=factory,
            processor=prepare,
        )
    )
    try:
        await asyncio.wait_for(entered.wait(), 5)
        duplicate = await execute_batch(
            batch_run_id=run.id,
            candidate_id=run.candidate_id,
            uow_factory=factory,
            processor=prepare,
        )
        assert duplicate is None
    finally:
        release.set()
        result = await task
    assert result.status == BatchRunStatus.NEEDS_ATTENTION
    assert result.succeeded == 0
    assert len(calls) == len(set(calls)) == len(run.job_ids)
    assert set(calls) == set(run.job_ids)
    async with factory() as uow:
        items = await uow.repositories.batch_runs.list_items(run.id)
        assert all(
            item.status == BatchItemStatus.NEEDS_CANDIDATE_ACTION for item in items
        )
        page = await uow.repositories.applications.list_by_status(
            candidate_id=run.candidate_id
        )
        assert len(page.items) == 2


async def test_cancellation_racing_finalization_wins_and_blocks_remaining_items(batch):
    run, factory = batch

    async def prepare(item):
        application_id = await store_preparation(item, factory)
        async with factory() as uow:
            current = await uow.repositories.batch_runs.get(
                run.id, candidate_id=run.candidate_id
            )
            await uow.repositories.batch_runs.update(
                replace(current, status=BatchRunStatus.CANCELLED)
            )
            await uow.commit()
        return application_id

    result = await execute_batch(
        batch_run_id=run.id,
        candidate_id=run.candidate_id,
        uow_factory=factory,
        processor=prepare,
    )
    assert result.status == BatchRunStatus.CANCELLED
    replay = await execute_batch(
        batch_run_id=run.id,
        candidate_id=run.candidate_id,
        uow_factory=factory,
        processor=prepare,
    )
    assert replay.status == BatchRunStatus.CANCELLED
    async with factory() as uow:
        items = await uow.repositories.batch_runs.list_items(run.id)
        assert sum(item.application_id is not None for item in items) == 1


async def test_lost_worker_replays_checkpoint_without_duplicate_application(batch):
    run, factory = batch

    async def crash_after_persist(item):
        await store_preparation(item, factory)
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await execute_batch(
            batch_run_id=run.id,
            candidate_id=run.candidate_id,
            uow_factory=factory,
            processor=crash_after_persist,
        )

    async def recover(item):
        return await store_preparation(item, factory)

    result = await execute_batch(
        batch_run_id=run.id,
        candidate_id=run.candidate_id,
        uow_factory=factory,
        processor=recover,
    )
    assert result.status == BatchRunStatus.NEEDS_ATTENTION
    async with factory() as uow:
        page = await uow.repositories.applications.list_by_status(
            candidate_id=run.candidate_id
        )
        assert len(page.items) == 2
        assert len({record.idempotency_key for record in page.items}) == 2


async def test_sql_connections_threads_and_receipts_are_owned_through_http(engine):
    owner = f"alice-{uuid.uuid4()}"
    thread = AssistantThread.create(owner)
    message = ThreadMessage.create_assistant(
        thread.id,
        "Prepared",
        tool_calls=[
            ToolCallRecord(
                id="preserved-receipt",
                name="prepare_application",
                status="BLOCKED",
                result_receipt={"status": "blocked"},
            )
        ],
    )
    async with SqlAlchemyUnitOfWork(engine=engine) as uow:
        await uow.repositories.assistant_threads.create_thread(thread)
        await uow.repositories.assistant_threads.add_message(message)
        await uow.repositories.tool_connections.upsert(
            ConnectionCapability(
                service_type=ServiceType.MODELS,
                name="Models",
                status=ConnectionStatus.DISCONNECTED,
                enabled=False,
            ),
            candidate_id=owner,
        )
        await uow.commit()
    app = FastAPI()
    app.include_router(assistant.router, prefix="/api")
    app.include_router(connections.router, prefix="/api")

    def factory():
        return SqlAlchemyUnitOfWork(engine=engine)

    app.dependency_overrides[assistant.get_uow] = factory
    app.dependency_overrides[connections.get_uow] = factory
    app.dependency_overrides[get_principal] = lambda: Principal(
        candidate_id=CandidateId(owner), is_local=True
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(f"/api/assistant/threads/{thread.id}/messages")
        assert response.status_code == 200
        receipt = response.json()[0]["tool_calls"][0]
        assert receipt["call_id"] == "preserved-receipt"
        assert receipt["status"] == "BLOCKED"
        assert receipt["output_result"] == {"status": "blocked"}
        app.dependency_overrides[get_principal] = lambda: Principal(
            candidate_id=CandidateId("bob"), is_local=True
        )
        assert (
            await client.get(f"/api/assistant/threads/{thread.id}/messages")
        ).status_code == 404
        inventory = (await client.get("/api/connections")).json()
        assert all(item["last_tested_at"] is None for item in inventory)
        assert (
            await client.patch(
                f"/api/assistant/threads/{thread.id}", json={"title": "stolen"}
            )
        ).status_code == 404


def test_legacy_connections_upgrade_and_guarded_downgrade(settings):
    # A separate database in the explicitly configured test instance.
    import psycopg

    name = "baseline_" + uuid.uuid4().hex
    admin = (
        settings.database.sync_url.replace("postgresql+psycopg:", "postgresql:").rsplit(
            "/", 1
        )[0]
        + "/postgres"
    )
    dsn = settings.database.url.rsplit("/", 1)[0] + "/" + name
    with psycopg.connect(admin, autocommit=True) as connection:
        connection.execute(f'CREATE DATABASE "{name}"')
    try:
        result = alembic("upgrade 0017_threads_connections", dsn)
        assert result.returncode == 0, result.stderr[-2000:]
        sync_dsn = dsn.replace("postgresql+asyncpg:", "postgresql:")
        with psycopg.connect(sync_dsn, autocommit=True) as connection:
            connection.execute(
                "INSERT INTO tool_connections (service_type, name, status, scopes) "
                "VALUES ('search', 'Legacy', 'disconnected', '{}')"
            )
        result = alembic("upgrade head", dsn)
        assert result.returncode == 0, result.stderr[-2000:]
        assert alembic("upgrade head", dsn).returncode == 0
        with psycopg.connect(sync_dsn, autocommit=True) as connection:
            assert (
                connection.execute(
                    "SELECT candidate_id FROM tool_connections"
                ).fetchone()[0]
                == "local-candidate"
            )
            connection.execute(
                "INSERT INTO tool_connections (candidate_id, service_type, name, status, scopes) "
                "VALUES ('bob', 'search', 'Owned', 'disconnected', '{}')"
            )
        refused = alembic("downgrade 0017_threads_connections", dsn)
        assert (
            refused.returncode != 0
            and "candidate-scoped connections exist" in refused.stderr
        )
        with psycopg.connect(sync_dsn, autocommit=True) as connection:
            assert (
                connection.execute("SELECT count(*) FROM tool_connections").fetchone()[
                    0
                ]
                == 2
            )
            connection.execute("DELETE FROM tool_connections WHERE candidate_id='bob'")
        assert alembic("downgrade 0017_threads_connections", dsn).returncode == 0
        assert alembic("upgrade head", dsn).returncode == 0
    finally:
        with psycopg.connect(admin, autocommit=True) as connection:
            connection.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


async def test_tool_receipt_is_saved_before_the_next_model_call_and_survives_provider_failure(
    engine,
):
    from types import SimpleNamespace

    from tests.fixtures.acceptance_app import FixtureSource

    from app.infrastructure.events.bus import InProcessEventBus
    from app.infrastructure.sources.registry import SourceRegistry

    owner = CandidateId(f"receipts-{uuid.uuid4()}")

    def factory():
        return SqlAlchemyUnitOfWork(engine=engine)

    inspected = []

    class Model:
        async def complete_structured(self, request, schema):
            if not inspected:
                inspected.append("searched")
                return SimpleNamespace(
                    parsed={
                        "tool": "search_jobs",
                        "arguments_json": '{"query":"Python"}',
                    }
                )
            async with factory() as uow:
                threads = await uow.repositories.assistant_threads.list_threads(
                    str(owner)
                )
                messages = await uow.repositories.assistant_threads.list_messages(
                    uuid.UUID(threads[0].id)
                )
                assert messages[-1].tool_calls[0].result_receipt["matches_found"] == 1
                inspected.append(messages[-1].tool_calls[0].id)
            raise RuntimeError("provider token must not enter the receipt")

    sources = SourceRegistry()
    sources.register_job_source(FixtureSource())
    app = FastAPI()
    app.state.sources = sources
    app.state.event_bus = InProcessEventBus()
    app.state.llm = Model()
    app.include_router(assistant.router, prefix="/api")
    app.dependency_overrides[assistant.get_uow] = factory
    app.dependency_overrides[get_principal] = lambda: Principal(
        candidate_id=owner, is_local=True
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        thread = (await client.post("/api/assistant/threads", json={})).json()
        reply = await client.post(
            f"/api/assistant/threads/{thread['id']}/messages",
            json={"content": "Find Python roles"},
        )
        assert reply.status_code == 201, reply.text
        receipt = reply.json()["tool_calls"][0]
        assert receipt["call_id"] == inspected[1]
        assert receipt["output_result"]["jobs"][0]["id"]
        assert "provider token" not in reply.text
        history = (
            await client.get(f"/api/assistant/threads/{thread['id']}/messages")
        ).json()
        assert history[-1]["tool_calls"][0]["call_id"] == receipt["call_id"]
        job_id = receipt["output_result"]["jobs"][0]["id"]
        async with factory() as uow:
            assert (
                await uow.repositories.jobs.get(JobId(job_id), candidate_id=owner)
                is not None
            )


async def test_production_batch_adapter_invokes_real_planner_and_replays_preparation(
    batch, settings, monkeypatch
):
    """The actual batch adapter creates owned application plans, not simulated IDs."""
    from types import SimpleNamespace

    from app.domain.common.clock import SystemClock, UuidGenerator
    from app.infrastructure.events.bus import InProcessEventBus
    from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider
    from app.workers import runtime as worker_runtime
    from app.workers.batch import _run
    from app.workers.runtime import WorkerRequestShim

    run, factory = batch
    runtime = SimpleNamespace(
        uow_factory=factory, clock=SystemClock(), ids=UuidGenerator(), settings=settings
    )
    shim = WorkerRequestShim(
        settings=settings, llm=FakeLLMProvider(), events=InProcessEventBus()
    )

    async def request_shim(_runtime):
        return shim

    monkeypatch.setattr(worker_runtime, "get_runtime", lambda: runtime)
    monkeypatch.setattr(worker_runtime, "request_shim", request_shim)
    result = await _run(str(run.id), str(run.candidate_id))
    assert result.status == BatchRunStatus.NEEDS_ATTENTION
    assert result.succeeded == 0
    assert (
        await _run(str(run.id), str(run.candidate_id))
    ).status == BatchRunStatus.NEEDS_ATTENTION
    async with factory() as uow:
        items = await uow.repositories.batch_runs.list_items(run.id)
        page = await uow.repositories.applications.list_by_status(
            candidate_id=run.candidate_id
        )
        assert len(page.items) == len(items) == 2
        assert {item.application_id for item in items} == {
            record.id for record in page.items
        }
        assert all(record.mode == OperationMode.PREPARE_ONLY for record in page.items)


async def test_assistant_preparation_replays_owned_plan_and_cannot_inspect_another_candidate(
    batch, settings
):
    from fastapi import HTTPException

    from app.application.application.runs import RunRegistry
    from app.infrastructure.events.bus import InProcessEventBus
    from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider
    from app.interfaces.api.routers.assistant_tools import AssistantTools
    from app.workers.runtime import WorkerRequestShim

    run, factory = batch
    request = WorkerRequestShim(
        settings=settings, llm=FakeLLMProvider(), events=InProcessEventBus()
    )
    request.app.state.run_registry = RunRegistry()
    tools = AssistantTools(
        request, Principal(candidate_id=run.candidate_id, is_local=True), factory
    )
    args = {"job_id": str(run.job_ids[0])}
    first = await tools.execute("prepare_application", args)
    replay = await tools.execute("prepare_application", args)
    assert first["application_id"] == replay["application_id"]
    assert first["submitted"] is False and first["opened_browser"] is False
    assert first["mode"] == OperationMode.PREPARE_ONLY.value
    assert (
        await tools.execute(
            "inspect_application", {"application_id": first["application_id"]}
        )
    )["job_id"] == args["job_id"]
    other = AssistantTools(
        request, Principal(candidate_id=CandidateId("other"), is_local=True), factory
    )
    with pytest.raises(HTTPException) as refused:
        await other.execute(
            "inspect_application", {"application_id": first["application_id"]}
        )
    assert refused.value.status_code == 404
    async with factory() as uow:
        rows = await uow.repositories.applications.list_by_status(
            candidate_id=run.candidate_id
        )
        assert len(rows.items) == 1


async def test_pause_and_immediate_resume_wait_for_current_claim_without_replaying_checkpoint(
    batch,
):
    run, factory = batch
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def prepare(item):
        calls.append(item.job_id)
        result = await store_preparation(item, factory)
        entered.set()
        await release.wait()
        return result

    first = asyncio.create_task(
        execute_batch(
            batch_run_id=run.id,
            candidate_id=run.candidate_id,
            uow_factory=factory,
            processor=prepare,
        )
    )
    try:
        await asyncio.wait_for(entered.wait(), 5)
        for status in [BatchRunStatus.PAUSED, BatchRunStatus.QUEUED]:
            async with factory() as uow:
                current = await uow.repositories.batch_runs.get(
                    run.id, candidate_id=run.candidate_id
                )
                await uow.repositories.batch_runs.update(
                    replace(current, status=status)
                )
                await uow.commit()
        assert (
            await execute_batch(
                batch_run_id=run.id,
                candidate_id=run.candidate_id,
                uow_factory=factory,
                processor=prepare,
            )
            is None
        )
    finally:
        release.set()
        result = await first
    assert result.status == BatchRunStatus.QUEUED
    result = await execute_batch(
        batch_run_id=run.id,
        candidate_id=run.candidate_id,
        uow_factory=factory,
        processor=prepare,
    )
    assert result.status == BatchRunStatus.NEEDS_ATTENTION
    assert len(calls) == len(set(calls)) == 2
