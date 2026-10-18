"""Native search refreshes owned listings and keeps unknowns distinct from vetoes."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime

import httpx
import pytest
from fastapi import FastAPI, Request

from app.application.application.runs import RunRegistry
from app.application.settings.use_cases import get_settings
from app.domain.common.ids import CandidateId, JobId
from app.domain.job_search.preferences import CompanyFilter
from app.domain.ports import Principal, RawJob
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.uow import InMemoryUnitOfWork
from app.infrastructure.events.bus import InProcessEventBus
from app.infrastructure.sources.registry import SourceRegistry
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import applications, jobs
from app.interfaces.api.routers.assistant_tools import AssistantTools
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.unit


class Source:
    name = "search_review_fixture"
    requires_credentials = False

    def __init__(self):
        self.fetched = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.delayed = False
        self.active = self.peak = 0
        self.raw = {
            f"https://employer.test/jobs/{index}": RawJob(
                source=self.name,
                external_id=str(index),
                url=f"https://employer.test/jobs/{index}",
                title="Python Engineer",
                company_raw=f"Employer {index}",
                remote=True,
                description_html=text,
                posted_at=datetime.now(UTC),
            )
            for index, text in enumerate(
                [
                    "We are accepting applicants in Egypt.",
                    "We cannot hire applicants in Egypt.",
                    "Remote worldwide. Geographic hiring rules not stated.",
                ]
            )
        }

    async def is_configured(self):
        return True

    async def search(self, query):
        return list(self.raw.values())

    async def get_job(self, url):
        self.fetched.append(url)
        self.active += 1
        self.peak = max(self.peak, self.active)
        self.started.set()
        try:
            if self.delayed:
                await self.release.wait()
            return self.raw[url]
        finally:
            self.active -= 1


def harness():
    shared = MemorySession()

    class LiveMemoryUnitOfWork(InMemoryUnitOfWork):
        async def __aenter__(self):
            await super().__aenter__()
            # This unit fixture exposes fresh committed data across callers.
            # SQL transaction isolation is verified separately in integration.
            self._session = shared
            self.repositories = self._build_repositories(shared)
            return self

    def factory():
        return LiveMemoryUnitOfWork()

    owner = CandidateId("owned-search-review")
    principal = Principal(candidate_id=owner, is_local=True)
    source = Source()
    app = FastAPI()
    app.state.sources = SourceRegistry()
    app.state.sources.register_job_source(source)
    app.state.event_bus = InProcessEventBus()
    app.state.run_registry = RunRegistry()
    app.state.fx_provider = None
    app.include_router(jobs.router)
    app.include_router(applications.router)
    app.dependency_overrides[get_principal] = lambda: principal
    app.dependency_overrides[jobs.get_uow] = factory
    app.dependency_overrides[applications.get_uow] = factory
    register_exception_handlers(app)
    tools = AssistantTools(Request({"type": "http", "app": app}), principal, factory)
    return app, tools, source, factory, owner


async def test_country_and_unknown_results_have_actual_details_and_exclusion_vetoes():
    app, tools, source, factory, owner = harness()
    result = await tools.execute(
        "search_jobs",
        {
            "query": "Find remote Python roles accepting Egypt",
            "roles": ["Python"],
            "workplace_types": ["REMOTE"],
            "eligibility_country": "EG",
        },
    )
    assert result["sources_queried"] == 1
    assert result["matches_found"] == 2
    assert len(source.fetched) == 3
    assert result["query_plan"]["requested"]["locations"] is None
    assert result["query_plan"]["effective_preferences"]["locations"] == []
    assert {entry["verification"]["geographic_hiring"] for entry in result["jobs"]} == {
        "confirmed",
        "unknown",
    }
    refused = result["excluded_jobs"][0]
    assert refused["excluded_reasons"] == ["geographic_hiring_excluded"]
    for entry in result["jobs"]:
        assert entry["verification"]["fit"] == "unscored"
        assert entry["verification"]["automatic_submission_authorized"] is False
        async with factory() as uow:
            saved = await uow.repositories.jobs.get(JobId(entry["id"]), candidate_id=owner)
            assert saved.raw_source_data["agent_search_review"]["ranking"] == entry["ranking"]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        reply = await client.post(
            "/applications/prepare",
            json={
                "job_id": refused["id"],
                "mode": "PREPARE_ONLY",
                "idempotency_key": "excluded",
            },
        )
        assert reply.status_code == 409, reply.text
        assert "country" in reply.text


async def test_exclusion_saved_during_detail_fetch_wins_before_results_are_recommended():
    _, tools, source, factory, owner = harness()
    source.delayed = True
    search = asyncio.create_task(
        tools.execute("search_jobs", {"query": "Python", "roles": ["Python"]})
    )
    await asyncio.wait_for(source.started.wait(), 2)
    try:
        async with factory() as uow:
            saved = await get_settings(uow=uow, candidate_id=owner)
            await uow.repositories.settings.update(
                owner,
                replace(saved.preferences, excluded_companies=CompanyFilter(names=("Employer 0",))),
                saved.version,
            )
            await uow.commit()
    finally:
        source.release.set()
    result = await search
    assert source.peak <= 3
    assert all(entry["company"] != "Employer 0" for entry in result["jobs"])
    assert any(
        "current_employer_or_domain_exclusion" in entry["excluded_reasons"]
        for entry in result["excluded_jobs"]
    )
