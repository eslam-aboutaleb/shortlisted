"""The real Celery task consumes committed operations without an enqueue acknowledgement."""

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker
from tests.unit.application.job.test_discovery import FakeSource, _prefs, _raw_job

from app.application.capabilities.operations import OperationService, OperationState
from app.config.settings import McpServerSettings
from app.domain.common.ids import CandidateId
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.repositories.sql.capability_operations import SqlOperationStore
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.workers import mcp_operations

pytestmark = pytest.mark.integration


async def test_celery_worker_polls_committed_search_after_request_process_exits(
    settings, monkeypatch
):
    config = settings.model_copy(
        deep=True,
        update={
            "mcp_server": McpServerSettings(
                enabled=True,
                worker_enabled=True,
                discovery_enabled=True,
                scopes=["discovery:write"],
            )
        },
    )
    config.compliance.allowed_sources = (*config.compliance.allowed_sources, "fake")
    engine = build_engine(config)
    owner = CandidateId(str(uuid4()))
    raw = _raw_job(posted_at=datetime.now(UTC))

    class Source(FakeSource):
        async def get_job(self, url):
            return raw

    source = Source([raw])
    monkeypatch.setattr(mcp_operations, "build_configured_sources", lambda _: (source,))
    store = SqlOperationStore(async_sessionmaker(engine, expire_on_commit=False))
    try:
        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            await uow.repositories.settings.update(owner, _prefs(), 0)
            await uow.commit()
        accepted, _ = await OperationService(store).start(
            str(owner), "search_jobs", "same", {"query": "AI Engineer"}
        )
        execute = mcp_operations.execute

        async def scoped_consumer():
            return await execute(config, principal=str(owner))

        monkeypatch.setattr(mcp_operations, "execute", scoped_consumer)
        result = await asyncio.to_thread(lambda: mcp_operations.poll_operations.apply().get())
        assert result == {"processed": 1}
        completed = await OperationService(store).get(str(owner), accepted.id)
        assert completed.state is OperationState.SUCCEEDED, completed.view()
        assert completed.result["jobs"]
        calls = len(source.search_calls)
        assert await asyncio.to_thread(lambda: mcp_operations.poll_operations.apply().get()) == {
            "processed": 0
        }
        assert len(source.search_calls) == calls
    finally:
        await engine.dispose()


def test_polling_schedule_is_on_by_default_and_can_be_switched_off(settings):
    from app.infrastructure.queue.celery_app import create_celery_app
    from app.workers.names import MCP_OPERATIONS_TASK

    assert "mcp-operations" in create_celery_app(settings).conf.beat_schedule
    off = settings.model_copy(update={"mcp_server": McpServerSettings(worker_enabled=False)})
    assert "mcp-operations" not in create_celery_app(off).conf.beat_schedule
    config = settings.model_copy(update={"mcp_server": McpServerSettings(worker_enabled=True)})
    entry = create_celery_app(config).conf.beat_schedule["mcp-operations"]
    assert entry["task"] == MCP_OPERATIONS_TASK
    assert entry["options"]["queue"] == "discovery"
    assert entry["schedule"] == 5.0
