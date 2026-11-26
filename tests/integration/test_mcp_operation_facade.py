"""Owned operation polling/cancellation and durable acceptance through the real facade."""

from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.application.capabilities.operations import OperationService, OperationState
from app.config.settings import McpServerSettings
from app.domain.common.ids import CandidateId
from app.domain.ports import Principal
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.repositories.sql.capability_operations import (
    SqlOperationStore,
)
from app.interfaces.api.routers import mcp_facade
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.integration


async def test_owned_operation_acceptance_replay_and_cancellation(settings):
    from tests.unit.application.job.test_discovery import FakeSource

    from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
    from app.infrastructure.sources.registry import SourceRegistry

    engine = build_engine(settings)
    store = SqlOperationStore(async_sessionmaker(engine, expire_on_commit=False))
    service = OperationService(store)
    owner = CandidateId(str(uuid4()))
    config = McpServerSettings(
        enabled=True,
        discovery_enabled=True,
        scopes=["discovery:write", "operations:read", "operations:cancel"],
    )
    app = FastAPI()
    app.state.settings = settings.model_copy(update={"mcp_server": config})
    app.state.sources = SourceRegistry()
    app.state.sources.register_job_source(FakeSource([]))
    app.dependency_overrides[mcp_facade.get_uow] = lambda: SqlAlchemyUnitOfWork(
        engine=engine
    )
    app.include_router(mcp_facade.router, prefix="/api")
    app.dependency_overrides[get_principal] = lambda: Principal(owner, is_local=True)
    app.dependency_overrides[mcp_facade.get_operation_store] = lambda: store
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:

            async def call(tool, arguments):
                return (
                    await client.post(
                        f"/api/mcp/v1/tools/{tool}", json={"arguments": arguments}
                    )
                ).json()

            accepted = await call(
                "search_jobs", {"query": "Python", "idempotency_key": "same"}
            )
            assert accepted["status"] == "accepted" and accepted["operation_id"]
            identity = accepted["operation_id"]
            replay = await call(
                "search_jobs", {"query": "Python", "idempotency_key": "same"}
            )
            assert (
                replay["operation_id"] == identity
                and replay["data"]["replayed"] is True
            )
            assert (
                await call("search_jobs", {"query": "Go", "idempotency_key": "same"})
            )["error"]["code"] == "conflict"
            assert (await call("get_operation", {"operation_id": identity}))["data"][
                "state"
            ] == "queued"
            stopped = await call("cancel_operation", {"operation_id": identity})
            assert (
                stopped["data"]["stopped"] is True
                and stopped["data"]["state"] == "cancelled"
            )
            foreign, _ = await service.start(str(uuid4()), "search_jobs", "same", {})
            for tool in ["get_operation", "cancel_operation"]:
                assert (await call(tool, {"operation_id": foreign.id}))["error"][
                    "code"
                ] == "not_found"
            config.discovery_enabled = False
            assert (
                await call(
                    "search_jobs", {"query": "Python", "idempotency_key": "disabled"}
                )
            )["error"]["code"] == "not_found"
            # Disabling new acceptance does not erase accepted work or its cancellation surface.
            assert (await call("get_operation", {"operation_id": identity}))["data"][
                "state"
            ] == "cancelled"
    finally:
        await engine.dispose()


async def test_campaign_command_replay_and_shared_rest_inspection(settings):
    from app.application.capabilities.campaigns import CampaignCommands
    from app.application.capabilities.delivery import OperationRunner
    from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
    from app.interfaces.api.routers import campaigns

    engine = build_engine(settings)
    owner = CandidateId(str(uuid4()))
    store = SqlOperationStore(async_sessionmaker(engine, expire_on_commit=False))

    def factory():
        return SqlAlchemyUnitOfWork(engine=engine)

    app = FastAPI()
    app.state.settings = settings.model_copy(
        update={
            "mcp_server": McpServerSettings(
                enabled=True,
                discovery_enabled=True,
                scopes=["campaigns:write", "campaigns:read", "operations:read"],
            )
        }
    )
    app.include_router(mcp_facade.router, prefix="/api")
    app.include_router(campaigns.router, prefix="/api")
    app.dependency_overrides[get_principal] = lambda: Principal(owner, is_local=True)
    app.dependency_overrides[mcp_facade.get_operation_store] = lambda: store
    app.dependency_overrides[mcp_facade.get_uow] = factory
    app.dependency_overrides[campaigns.get_uow] = factory
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            args = {
                "query": "Python",
                "idempotency_key": "campaign",
                "roles": ["Python"],
                "source_names": ["fixture"],
            }
            started = (
                await client.post(
                    "/api/mcp/v1/tools/create_campaign", json={"arguments": args}
                )
            ).json()
            assert started["status"] == "accepted"
            runner = OperationRunner(
                store,
                CampaignCommands(factory, ("fixture",)).handlers(),
                principal=str(owner),
            )
            assert await runner.run_once()
            saved = await OperationService(store).get(
                str(owner), started["operation_id"]
            )
            assert saved.state is OperationState.SUCCEEDED
            identity = saved.result["campaign_id"]
            rest = (await client.get(f"/api/campaigns/{identity}")).json()
            external = (
                await client.post(
                    "/api/mcp/v1/tools/inspect_campaign",
                    json={"arguments": {"campaign_id": identity}},
                )
            ).json()["data"]
            assert external["id"] == rest["id"]
            assert external["preferences"] == rest["preferences"]
            assert external["preferences"]["included_roles"] == ["Python"]
            assert external["submission_authorized"] is False
            replay = (
                await client.post(
                    "/api/mcp/v1/tools/create_campaign", json={"arguments": args}
                )
            ).json()
            assert (
                replay["operation_id"] == started["operation_id"]
                and replay["data"]["replayed"]
            )
            assert not await runner.run_once()
            app.dependency_overrides[get_principal] = lambda: Principal(
                CandidateId(str(uuid4())), is_local=True
            )
            foreign = (
                await client.post(
                    "/api/mcp/v1/tools/inspect_campaign",
                    json={"arguments": {"campaign_id": identity}},
                )
            ).json()
            assert foreign["error"]["code"] == "not_found"
    finally:
        await engine.dispose()
