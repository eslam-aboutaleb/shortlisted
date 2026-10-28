"""Real SQL revocation across REST, assistant and scheduled discovery."""

from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, Request
from tests.unit.application.job.test_discovery import FakeSource, _prefs

from app.application.connections.effective import EffectiveCapabilityResolver, guard_sources
from app.domain.common.clock import SystemClock, UuidGenerator
from app.domain.common.errors import BlockedError
from app.domain.common.ids import CandidateId
from app.domain.connections.capability import ServiceType
from app.domain.ports import JobQuery, Principal
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.events.bus import InProcessEventBus
from app.infrastructure.fx.fake_fx import FakeFXRateProvider
from app.infrastructure.sources.registry import SourceRegistry
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import connections, discovery
from app.interfaces.api.routers.assistant_tools import AssistantTools
from app.interfaces.api.routers.deps import get_principal
from app.workers.discovery import DiscoveryDeps, DiscoveryRequest, discover

pytestmark = pytest.mark.integration


async def test_disable_search_blocks_all_entry_points(settings):
    engine = build_engine(settings)
    owner, other = CandidateId(str(uuid4())), CandidateId(str(uuid4()))
    sources = (FakeSource([]), FakeSource([]))
    sources[1].name = "second"
    registry = SourceRegistry()
    for source in sources:
        registry.register_job_source(source)
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(connections.router, prefix="/api")
    app.include_router(discovery.router, prefix="/api")
    app.state.sources = registry
    app.state.settings = settings
    app.state.event_bus = InProcessEventBus()
    app.state.discovery_runs = discovery._RunRegistry()
    app.state.fx_provider = FakeFXRateProvider()

    def factory():
        return SqlAlchemyUnitOfWork(engine=engine)

    current = Principal(owner, is_local=True)
    app.dependency_overrides[get_principal] = lambda: current
    app.dependency_overrides[connections.get_uow] = factory
    app.dependency_overrides[discovery.get_uow] = factory
    app.dependency_overrides[discovery.get_task_uow] = lambda: factory
    handle = guard_sources(sources, EffectiveCapabilityResolver(factory, str(owner)))[0]
    try:
        async with factory() as uow:
            for candidate in (owner, other):
                await uow.repositories.settings.update(candidate, _prefs(), expected_version=0)
            await uow.commit()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            assert (await client.post("/api/connections/search/disconnect")).status_code == 200
            denied = await client.post("/api/search", json={"idempotency_key": str(uuid4())})
            assert denied.status_code == 409
            assert denied.json()["code"] == "USER_DISABLED"
            tools = AssistantTools(Request({"type": "http", "app": app}), current, factory)
            result = await tools.execute("search_jobs", {"query": "engineer"})
            assert result["status"] == "blocked"
            deps = DiscoveryDeps(
                uow_factory=factory,
                run_writer=lambda _: None,
                sources=sources,
                fx_provider=FakeFXRateProvider(),
                events=InProcessEventBus(),
                settings=settings,
                clock=SystemClock(),
                ids=UuidGenerator(),
            )
            key = str(uuid4())
            result = await discover(
                DiscoveryRequest(owner, key, _prefs().to_dict()), deps, run_id=str(uuid4())
            )
            assert result.raw == 0
            with pytest.raises(BlockedError, match="USER_DISABLED"):
                await handle.search(JobQuery(keywords=("engineer",)))
            assert all(not source.search_calls for source in sources)
            current = Principal(other, is_local=True)
            response = await client.post("/api/search", json={"idempotency_key": str(uuid4())})
            assert response.status_code == 202
            held = app.state.discovery_runs.get(other, response.json()["run_key"])
            await held.task
            assert all(source.search_calls for source in sources)
            async with factory() as uow:
                assert (
                    await uow.repositories.tool_connections.get(
                        ServiceType.SEARCH, candidate_id=str(other)
                    )
                    is None
                )
                recorded = await uow.repositories.search_runs.find_run(
                    candidate_id=owner, run_key=key
                )
                assert recorded["jobs_discovered"] == 0
    finally:
        await app.state.discovery_runs.close_all()
        await engine.dispose()


async def test_queued_worker_engine_observes_browser_revocation(settings, monkeypatch):
    from dataclasses import replace
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from tests.unit.application.job.test_discovery import _raw_job

    from app.application.application.execute import ExecutionRequest, StartApplicationUseCase
    from app.application.job.discovery import normalize_raw_job
    from app.domain.common.ids import ApplicationId, SessionId
    from app.domain.connections.capability import ConnectionCapability, ConnectionStatus
    from app.domain.ports import ApplicationRecord, ApplicationStatus, OperationMode
    from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider
    from app.interfaces.api.routers import applications
    from app.workers.runtime import application_workspace, build_runtime

    engine = build_engine(settings)
    owner = CandidateId(str(uuid4()))
    identity = ApplicationId(str(uuid4()))
    job = normalize_raw_job(_raw_job(), id_generator=UuidGenerator())
    now = datetime.now(UTC)

    def factory():
        return SqlAlchemyUnitOfWork(engine=engine)

    sessions = SimpleNamespace(open=AsyncMock())
    monkeypatch.setattr(applications, "_session_factory", lambda *a, **kw: sessions)
    runtime = replace(
        build_runtime(
            settings, sources=(), fx_provider=FakeFXRateProvider(), llm=FakeLLMProvider()
        ),
        uow_factory=factory,
    )
    try:
        async with factory() as uow:
            await uow.repositories.job_store.save_discovered(
                candidate_id=owner, jobs=(job,), discovered_at=now
            )
            await uow.repositories.applications.create(
                ApplicationRecord(
                    id=identity,
                    candidate_id=owner,
                    job_id=job.id,
                    status=ApplicationStatus.DISCOVERED,
                    mode=OperationMode.FILL_ONLY,
                    idempotency_key=str(uuid4()),
                    attempt=1,
                    submission_token=str(uuid4()),
                    created_at=now,
                    updated_at=now,
                )
            )
            await uow.commit()
        async with application_workspace(runtime)(
            SimpleNamespace(application_id=identity, candidate_id=owner)
        ) as workspace:
            async with factory() as writer:
                await writer.repositories.tool_connections.upsert(
                    ConnectionCapability(
                        ServiceType.BROWSER, "Browser", ConnectionStatus.DISCONNECTED, enabled=False
                    ),
                    candidate_id=str(owner),
                )
                await writer.commit()
            with pytest.raises(BlockedError) as denied:
                await StartApplicationUseCase(workspace.engine).execute(
                    ExecutionRequest(
                        application_id=identity,
                        candidate_id=owner,
                        job_id=job.id,
                        session_id=SessionId(str(uuid4())),
                        job=job,
                        url=job.job_url,
                        mode=OperationMode.FILL_ONLY,
                    )
                )
            assert denied.value.rule == "USER_DISABLED"
            sessions.open.assert_not_called()
    finally:
        await engine.dispose()
