"""Actual refresh HTTP/SQL calls preserve ownership and concurrent candidate decisions."""

import asyncio
import uuid
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, Request
from sqlalchemy import select
from tests.fixtures.acceptance_app import FixtureSource, fixture_settings
from tests.integration.test_agent_baseline_sql import engine, migrated_database  # noqa: F401

from app.application.application.runs import RunRegistry
from app.application.settings.use_cases import get_settings
from app.domain.common.ids import CandidateId, JobId
from app.domain.common.text_norm import JobStatus
from app.domain.job_search.preferences import CompanyFilter
from app.domain.ports import Principal
from app.infrastructure.db.models import Setting
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.events.bus import InProcessEventBus
from app.infrastructure.sources.registry import SourceRegistry
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import applications, jobs
from app.interfaces.api.routers.assistant_tools import AssistantTools
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.integration


async def test_owned_refresh_preserves_a_candidate_decision_and_live_exclusions(engine):  # noqa: F811
    owner = CandidateId(f"evidence-{uuid.uuid4()}")
    entered, release = asyncio.Event(), asyncio.Event()
    delayed = False
    fetched = []

    class Source(FixtureSource):
        async def get_job(self, url):
            fetched.append(url)
            if delayed:
                entered.set()
                await release.wait()
            return await super().get_job(url)

    def factory():
        return SqlAlchemyUnitOfWork(engine=engine)

    principal = Principal(candidate_id=owner, is_local=True)
    app = FastAPI()
    app.state.sources = SourceRegistry()
    app.state.sources.register_job_source(Source())
    app.state.event_bus = InProcessEventBus()
    app.state.fx_provider = None
    app.state.settings = fixture_settings()
    app.state.run_registry = RunRegistry()
    app.include_router(jobs.router)
    app.include_router(applications.router)
    register_exception_handlers(app)
    app.dependency_overrides[get_principal] = lambda: principal
    app.dependency_overrides[jobs.get_uow] = factory
    app.dependency_overrides[applications.get_uow] = factory
    tools = AssistantTools(
        Request({"type": "http", "app": app}),
        SimpleNamespace(candidate_id=owner),
        factory,
    )
    result = await tools.execute("search_jobs", {"query": "Python"})
    identity = result["jobs"][0]["id"]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        app.dependency_overrides[get_principal] = lambda: Principal(
            candidate_id=CandidateId("other"), is_local=True
        )
        before = len(fetched)
        assert (
            await client.post(
                f"/jobs/{identity}/refresh", json={"eligibility_country": "EG"}
            )
        ).status_code == 404
        assert len(fetched) == before
        app.dependency_overrides[get_principal] = lambda: principal
        assert (
            await client.post(f"/jobs/{identity}/refresh", json={"verified": True})
        ).status_code == 422
        delayed = True
        task = asyncio.create_task(
            client.post(f"/jobs/{identity}/refresh", json={"eligibility_country": "EG"})
        )
        await asyncio.wait_for(entered.wait(), 2)
        try:
            async with factory() as uow:
                record = await uow.repositories.jobs.get(
                    JobId(identity), candidate_id=owner
                )
                await uow.repositories.jobs.upsert(
                    replace(record, status=JobStatus.SHORTLISTED)
                )
                await uow.commit()
        finally:
            release.set()
        refreshed = await task
        assert refreshed.status_code == 200, refreshed.text
        evidence = refreshed.json()["listing_evidence"]
        assert evidence["status"] == "refreshed"
        assert evidence["geographic_eligibility"]["state"] == "confirmed"
        assert evidence["geographic_eligibility"]["work_authorization"] == "unknown"
        saved = (await client.get(f"/jobs/{identity}")).json()
        assert saved["status"] == "SHORTLISTED"
        assert saved["listing_evidence"] == evidence
        delayed = False
        repeated = await tools.execute("search_jobs", {"query": "Python"})
        assert repeated["jobs"][0]["id"] == identity
        assert (await client.get(f"/jobs/{identity}")).json()["status"] == "SHORTLISTED"

        async with factory() as stale_reader:
            original = await get_settings(uow=stale_reader, candidate_id=owner)
            # Ensure this session has an actual ORM settings row cached.
            await stale_reader.repositories.settings.update(
                owner, original.preferences, original.version
            )
            await stale_reader.commit()
            original = await get_settings(uow=stale_reader, candidate_id=owner)
            # Keep a strong reference: SQLAlchemy's identity map holds only
            # weak references to otherwise clean ORM rows.
            cached = await stale_reader.session.scalar(
                select(Setting).where(Setting.candidate_id == str(owner))
            )
            assert cached is not None
            async with factory() as writer:
                await writer.repositories.settings.update(
                    owner,
                    replace(
                        original.preferences,
                        excluded_companies=CompanyFilter(
                            names=("Acceptance Fixture Employer Inc.",)
                        ),
                    ),
                    original.version,
                )
                await writer.commit()
            assert (
                await get_settings(uow=stale_reader, candidate_id=owner)
            ).preferences.excluded_companies.names
            assert cached.version > original.version
        before = len(fetched)
        refused = await client.post(
            "/applications/prepare",
            json={
                "job_id": identity,
                "mode": "PREPARE_ONLY",
                "idempotency_key": str(uuid.uuid4()),
            },
        )
        assert refused.status_code == 409, refused.text
        assert len(fetched) == before, (
            "Exclusion must be checked before touching the employer source"
        )
