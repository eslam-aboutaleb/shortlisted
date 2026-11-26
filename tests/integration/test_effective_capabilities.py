"""Real SQL revocation across REST, assistant and scheduled discovery."""

from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, Request
from tests.unit.application.job.test_discovery import FakeSource, _prefs

from app.application.connections.effective import (
    EffectiveCapabilityResolver,
    guard_sources,
)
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
                await uow.repositories.settings.update(
                    candidate, _prefs(), expected_version=0
                )
            await uow.commit()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            assert (
                await client.post("/api/connections/search/disconnect")
            ).status_code == 200
            denied = await client.post(
                "/api/search", json={"idempotency_key": str(uuid4())}
            )
            assert denied.status_code == 409
            assert denied.json()["code"] == "USER_DISABLED"
            tools = AssistantTools(
                Request({"type": "http", "app": app}), current, factory
            )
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
                DiscoveryRequest(owner, key, _prefs().to_dict()),
                deps,
                run_id=str(uuid4()),
            )
            assert result.raw == 0
            with pytest.raises(BlockedError, match="USER_DISABLED"):
                await handle.search(JobQuery(keywords=("engineer",)))
            assert all(not source.search_calls for source in sources)
            current = Principal(other, is_local=True)
            response = await client.post(
                "/api/search", json={"idempotency_key": str(uuid4())}
            )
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

    from app.application.application.execute import (
        ExecutionRequest,
        StartApplicationUseCase,
    )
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
            settings,
            sources=(),
            fx_provider=FakeFXRateProvider(),
            llm=FakeLLMProvider(),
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
                        ServiceType.BROWSER,
                        "Browser",
                        ConnectionStatus.DISCONNECTED,
                        enabled=False,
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


async def test_provider_restrictions_are_account_scoped_across_api_assistant_and_worker(
    settings,
):
    from app.application.connections.providers import source_provider_id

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
    provider_id = source_provider_id(sources[0])
    path = f"/api/connections/search/providers/{provider_id}/configure"
    try:
        async with factory() as uow:
            for candidate in (owner, other):
                await uow.repositories.settings.update(
                    candidate, _prefs(), expected_version=0
                )
            await uow.commit()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            initial = await client.get("/api/connections/search/providers")
            assert initial.status_code == 200
            assert len(initial.json()) == 2
            assert all(p["authorized"] and p["revision"] == 0 for p in initial.json())
            assert all(
                p["healthy"] is None and not p["operational"] for p in initial.json()
            )
            denied_scope = await client.post(
                path,
                json={
                    "enabled": True,
                    "expected_revision": 0,
                    "allowed_scopes": ["submit"],
                },
            )
            assert denied_scope.status_code == 422
            disabled = await client.post(
                path, json={"enabled": False, "expected_revision": 0}
            )
            assert disabled.status_code == 200
            assert disabled.json()["reason"] == "PROVIDER_DISABLED"
            assert disabled.json()["revision"] == 1
            stale = await client.post(
                path, json={"enabled": True, "expected_revision": 0}
            )
            assert stale.status_code == 409
            response = await client.post(
                "/api/search", json={"idempotency_key": str(uuid4())}
            )
            assert response.status_code == 202
            await app.state.discovery_runs.get(owner, response.json()["run_key"]).task
            tools = AssistantTools(
                Request({"type": "http", "app": app}), current, factory
            )
            result = await tools.execute("search_jobs", {"query": "engineer"})
            assert result["status"] != "blocked"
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
            await discover(
                DiscoveryRequest(owner, str(uuid4()), _prefs().to_dict()),
                deps,
                run_id=str(uuid4()),
            )
            with pytest.raises(BlockedError, match="PROVIDER_DISABLED"):
                await handle.search(JobQuery(keywords=("engineer",)))
            assert not sources[0].search_calls
            assert sources[1].search_calls
            current = Principal(other, is_local=True)
            other_list = (await client.get("/api/connections/search/providers")).json()
            assert all(p["authorized"] and p["revision"] == 0 for p in other_list)
            await guard_sources(
                sources, EffectiveCapabilityResolver(factory, str(other))
            )[0].search(JobQuery(keywords=("engineer",)))
            assert sources[0].search_calls
            current = Principal(owner, is_local=True)
            restricted = await client.post(
                path,
                json={
                    "enabled": True,
                    "expected_revision": 1,
                    "allowed_scopes": ["inspect_job"],
                },
            )
            assert restricted.status_code == 200
            assert restricted.json()["allowed_scopes"] == ["inspect_job"]
            with pytest.raises(BlockedError, match="SCOPE_RESTRICTED"):
                await handle.search(JobQuery(keywords=("engineer",)))
            disabled_again = await client.post(
                path, json={"enabled": False, "expected_revision": 2}
            )
            assert disabled_again.status_code == 200
            restored = await client.post(
                path, json={"enabled": True, "expected_revision": 3}
            )
            assert restored.status_code == 200
            assert restored.json()["allowed_scopes"] == ["inspect_job"]
            await client.post("/api/connections/search/disconnect")
            assert all(
                not p["authorized"]
                for p in (await client.get("/api/connections/search/providers")).json()
            )
    finally:
        await app.state.discovery_runs.close_all()
        await engine.dispose()


async def test_provider_settings_compare_and_swap_prevents_concurrent_lost_updates(
    settings,
):
    import asyncio

    from app.domain.connections.capability import ProviderPreference

    engine = build_engine(settings)
    owner = str(uuid4())
    preference = ProviderPreference(ServiceType.SEARCH, "fixture:board")

    async def save(expected_revision, enabled):
        from dataclasses import replace

        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            changed = await uow.repositories.tool_connections.configure_provider(
                replace(preference, enabled=enabled),
                candidate_id=owner,
                expected_revision=expected_revision,
            )
            await uow.commit()
            return changed

    try:
        assert sorted(await asyncio.gather(save(0, True), save(0, False))) == [
            False,
            True,
        ]
        assert sorted(await asyncio.gather(save(1, True), save(1, False))) == [
            False,
            True,
        ]
        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            current = await uow.repositories.tool_connections.get_provider(
                ServiceType.SEARCH, "fixture:board", candidate_id=owner
            )
            assert current.revision == 2
            assert (
                await uow.repositories.tool_connections.get_provider(
                    ServiceType.SEARCH, "fixture:board", candidate_id=str(uuid4())
                )
                is None
            )
    finally:
        await engine.dispose()


async def test_tool_discovery_reads_provider_restrictions_for_each_account(settings):
    from app.application.connections.providers import source_provider_id
    from app.config.settings import McpServerSettings
    from app.interfaces.api.routers import assistant, mcp_facade

    engine = build_engine(settings)
    owner, other = CandidateId(str(uuid4())), CandidateId(str(uuid4()))
    source = FakeSource([])
    app = FastAPI()
    register_exception_handlers(app)
    app.state.sources = SourceRegistry()
    app.state.sources.register_job_source(source)
    app.state.settings = settings.model_copy(
        update={
            "mcp_server": McpServerSettings(
                enabled=True,
                discovery_enabled=True,
                preparation_enabled=True,
                scopes=[
                    "jobs:read",
                    "discovery:write",
                    "operations:cancel",
                    "operations:read",
                    "applications:prepare",
                ],
            )
        }
    )
    for router in (connections.router, assistant.router, mcp_facade.router):
        app.include_router(router, prefix="/api")

    def factory():
        return SqlAlchemyUnitOfWork(engine=engine)

    current = Principal(owner, is_local=True)
    app.dependency_overrides[get_principal] = lambda: current
    for dependency in (connections.get_uow, assistant.get_uow, mcp_facade.get_uow):
        app.dependency_overrides[dependency] = factory
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            initial = (await client.get("/api/mcp/v1/tools")).json()["tools"]
            assert {"search_jobs", "verify_job", "list_jobs"} <= {
                t["name"] for t in initial
            }
            path = f"/api/connections/search/providers/{source_provider_id(source)}/configure"
            assert (
                await client.post(
                    path,
                    json={
                        "enabled": True,
                        "expected_revision": 0,
                        "allowed_scopes": ["inspect_job"],
                    },
                )
            ).status_code == 200
            filtered = {
                t["name"]
                for t in (await client.get("/api/mcp/v1/tools")).json()["tools"]
            }
            assert "search_jobs" not in filtered and "verify_job" in filtered
            assert "cancel_operation" in filtered and "list_jobs" in filtered
            caps = {
                t["name"]: t
                for t in (await client.get("/api/assistant/capabilities")).json()
            }
            assert caps["search_jobs"]["state"] == "unavailable"
            assert caps["search_jobs"]["reason"] == "SCOPE_RESTRICTED"
            assert caps["verify_job"]["state"] == "available"
            denied = await client.post(
                "/api/mcp/v1/tools/search_jobs",
                json={"arguments": {"query": "Engineer", "idempotency_key": "denied"}},
            )
            # The caller holds the tool's scope, so its existence is no
            # secret: the call fails as unavailable with the reason, never
            # as an unknown tool.
            assert denied.json()["error"]["code"] == "unavailable"
            assert "not allowed this operation" in denied.json()["error"]["message"]
            assert not source.search_calls
            current = Principal(other, is_local=True)
            other_tools = {
                t["name"]
                for t in (await client.get("/api/mcp/v1/tools")).json()["tools"]
            }
            assert "search_jobs" in other_tools
            current = Principal(owner, is_local=True)
            await client.post("/api/connections/search/disconnect")
            disabled = {
                t["name"]
                for t in (await client.get("/api/mcp/v1/tools")).json()["tools"]
            }
            assert not {"search_jobs", "verify_job"} & disabled
            assert {"cancel_operation", "get_operation", "list_jobs"} <= disabled
    finally:
        await engine.dispose()
