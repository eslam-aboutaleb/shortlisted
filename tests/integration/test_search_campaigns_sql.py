"""Campaign snapshots survive HTTP reload and scope search/checkpoints to their owner."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, Request
from tests.fixtures.acceptance_app import FixtureSource
from tests.integration.test_agent_baseline_sql import engine, migrated_database  # noqa: F401

from app.application.settings.use_cases import get_settings
from app.domain.common.ids import CandidateId
from app.domain.job_search.preferences import CompanyFilter
from app.domain.ports import Principal
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.events.bus import InProcessEventBus
from app.infrastructure.sources.registry import SourceRegistry
from app.interfaces.api.routers import campaigns
from app.interfaces.api.routers.assistant_tools import AssistantTools
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.integration


async def test_campaign_snapshot_lifecycle_isolation_and_real_discovery(engine):  # noqa: F811
    owner = CandidateId(f"campaign-{uuid.uuid4()}")
    principal = Principal(candidate_id=owner, is_local=True)

    def factory():
        return SqlAlchemyUnitOfWork(engine=engine)

    async with factory() as uow:
        settings = await get_settings(uow=uow, candidate_id=owner)
        await uow.repositories.settings.update(
            owner,
            replace(
                settings.preferences,
                locations=("Egypt",),
                excluded_companies=CompanyFilter(names=("Excluded Employer",)),
            ),
            settings.version,
        )
        await uow.commit()
    app = FastAPI()
    app.include_router(campaigns.router)
    app.state.sources = SourceRegistry()
    app.state.sources.register_job_source(FixtureSource())
    app.state.event_bus = InProcessEventBus()
    app.state.fx_provider = None
    app.dependency_overrides[get_principal] = lambda: principal
    app.dependency_overrides[campaigns.get_uow] = factory
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        created = await client.post(
            "/campaigns", json={"query": "Python", "roles": ["Python"]}
        )
        assert created.status_code == 201, created.text
        data = created.json()
        identity = data["id"]
        assert data["preferences"]["locations"] == ["Egypt"]
        assert data["preferences"]["excluded_companies"]["names"] == [
            "Excluded Employer"
        ]
        assert data["submission_authorized"] is False
        assert (await client.get(f"/campaigns/{identity}")).json() == data
        assert (await client.get("/campaigns")).json() == [data]
        assert (
            await client.post(
                "/campaigns", json={"query": "X", "source_names": ["fake"]}
            )
        ).status_code == 422
        assert (
            await client.post("/campaigns", json={"query": "X", "user_approved": True})
        ).status_code == 422

        app.dependency_overrides[get_principal] = lambda: Principal(
            candidate_id=CandidateId("other-owner"), is_local=True
        )
        assert (await client.get(f"/campaigns/{identity}")).status_code == 404
        assert (await client.get("/campaigns")).json() == []
        assert (
            await client.patch(
                f"/campaigns/{identity}",
                json={"status": "CANCELLED", "expected_revision": 1},
            )
        ).status_code == 404
        app.dependency_overrides[get_principal] = lambda: principal

        # Changing saved settings cannot mutate an existing campaign snapshot.
        async with factory() as uow:
            settings = await get_settings(uow=uow, candidate_id=owner)
            await uow.repositories.settings.update(
                owner,
                replace(settings.preferences, included_roles=("Unrelated",)),
                settings.version,
            )
            await uow.commit()
        request = Request({"type": "http", "app": app, "method": "POST", "path": "/"})
        tools = AssistantTools(request, SimpleNamespace(candidate_id=owner), factory)
        result = await tools.execute(
            "search_jobs", {"query": "Unrelated", "campaign_id": identity}
        )
        assert result["status"] == "completed"
        assert result["matches_found"] == 1
        assert result["campaign_id"] == identity
        checkpoint = (await client.get(f"/campaigns/{identity}")).json()
        assert checkpoint["last_run_key"] == result["run_key"]
        assert checkpoint["preferences_version"] == data["preferences_version"]

        changes = await asyncio.gather(
            *(
                client.patch(
                    f"/campaigns/{identity}",
                    json={"status": status, "expected_revision": 2},
                )
                for status in ("PAUSED", "CANCELLED")
            )
        )
        assert sorted(response.status_code for response in changes) == [200, 409]
        blocked = await tools.execute(
            "search_jobs", {"query": "Python", "campaign_id": identity}
        )
        assert blocked["status"] == "blocked"
        assert blocked["jobs"] == []
