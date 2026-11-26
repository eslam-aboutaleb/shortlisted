"""A native turn commits SQL evidence and observes an exclusion saved during fetch."""

import asyncio
import uuid
from dataclasses import replace

import httpx
import pytest
from fastapi import FastAPI
from tests.fixtures.acceptance_app import FixtureModel, fixture_settings
from tests.integration.test_agent_baseline_sql import engine, migrated_database  # noqa: F401
from tests.unit.interfaces.test_search_followthrough import Source

from app.application.application.runs import RunRegistry
from app.application.settings.use_cases import get_settings
from app.domain.common.ids import CandidateId
from app.domain.job_search.preferences import CompanyFilter
from app.domain.ports import Principal
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.events.bus import InProcessEventBus
from app.infrastructure.sources.registry import SourceRegistry
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import applications, assistant, campaigns, jobs
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.integration


async def test_native_turn_keeps_typed_criteria_owned_evidence_and_current_vetoes(
    engine,
):  # noqa: F811
    owner = CandidateId(f"search-followthrough-{uuid.uuid4()}")
    principal = Principal(candidate_id=owner, is_local=True)
    source = Source()
    source.delayed = True

    def factory():
        return SqlAlchemyUnitOfWork(engine=engine)

    app = FastAPI()
    app.state.settings = fixture_settings()
    app.state.llm = FixtureModel()
    app.state.sources = SourceRegistry()
    app.state.sources.register_job_source(source)
    app.state.event_bus = InProcessEventBus()
    app.state.run_registry = RunRegistry()
    app.state.fx_provider = None
    for router in (applications, assistant, campaigns, jobs):
        app.include_router(router.router, prefix="/api")
        app.dependency_overrides[router.get_uow] = factory
    app.dependency_overrides[get_principal] = lambda: principal
    register_exception_handlers(app)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        thread = (await client.post("/api/assistant/threads", json={})).json()["id"]
        response = asyncio.create_task(
            client.post(
                f"/api/assistant/threads/{thread}/messages",
                json={"content": "Find remote Python roles accepting Egypt"},
            )
        )
        await asyncio.wait_for(source.started.wait(), 10)
        try:
            async with factory() as writer:
                settings = await get_settings(uow=writer, candidate_id=owner)
                await writer.repositories.settings.update(
                    owner,
                    replace(
                        settings.preferences,
                        excluded_companies=CompanyFilter(names=("Employer 0",)),
                    ),
                    settings.version,
                )
                await writer.commit()
        finally:
            source.release.set()
        result = await response
        assert result.status_code == 201, result.text
        calls = result.json()["tool_calls"]
        assert [call["tool_name"] for call in calls] == ["search_jobs"]
        receipt = calls[0]["output_result"]
        assert receipt["sources_queried"] == 1
        assert receipt["matches_found"] == 1
        assert len(receipt["excluded_jobs"]) == 2
        assert receipt["query_plan"]["requested"]["locations"] is None
        assert receipt["query_plan"]["requested"]["eligibility_country"] == "EG"
        identity = receipt["jobs"][0]["id"]
        saved = (await client.get(f"/api/jobs/{identity}")).json()
        assert saved["listing_evidence"]["geographic_eligibility"]["state"] == "unknown"
        assert saved["search_review"]["checks"]["fit"] == "unscored"
        assert saved["search_review"]["ranking"] == receipt["jobs"][0]["ranking"]
        history = (await client.get(f"/api/assistant/threads/{thread}/messages")).json()
        assert history[-1]["tool_calls"][0]["call_id"] == calls[0]["call_id"]
        assert history[-1]["tool_calls"][0]["output_result"] == receipt
        before = len(source.fetched)
        principal = Principal(
            candidate_id=CandidateId("another-search-candidate"), is_local=True
        )
        assert (await client.get(f"/api/jobs/{identity}")).status_code == 404
        assert (
            await client.get(f"/api/assistant/threads/{thread}/messages")
        ).status_code == 404
        assert len(source.fetched) == before
        principal = Principal(candidate_id=owner, is_local=True)
        for entry in receipt["excluded_jobs"]:
            refused = await client.post(
                "/api/applications/prepare",
                json={
                    "job_id": entry["id"],
                    "mode": "PREPARE_ONLY",
                    "idempotency_key": str(uuid.uuid4()),
                },
            )
            assert refused.status_code == 409, refused.text
