"""Real SQL conflicts preserve job identity, fresh details and candidate decisions."""

import asyncio
import uuid
from dataclasses import replace
from datetime import UTC, datetime

import httpx
import pytest
from fastapi import FastAPI, Request
from sqlalchemy import event, select
from tests.integration.test_agent_baseline_sql import engine, migrated_database  # noqa: F401
from tests.integration.test_discovery_stores import _job
from tests.unit.interfaces.test_search_followthrough import Source

from app.domain.common.ids import CandidateId
from app.domain.common.text_norm import JobStatus
from app.domain.ports import Principal
from app.infrastructure.db.models import Job as JobModel
from app.infrastructure.db.repositories.sql.job import SqlJobRepository
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.events.bus import InProcessEventBus
from app.infrastructure.sources.registry import SourceRegistry
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import jobs
from app.interfaces.api.routers.assistant_tools import AssistantTools
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.integration


def factory_for(db_engine):
    return lambda: SqlAlchemyUnitOfWork(engine=db_engine)


async def test_two_uncommitted_searches_share_one_job_identity(engine):  # noqa: F811
    factory = factory_for(engine)
    owner = CandidateId(f"job-race-{uuid.uuid4()}")
    first_job = _job(str(uuid.uuid4()), title="First search")
    second_job = replace(first_job, id=str(uuid.uuid4()), title="Second search")
    entered = asyncio.Event()

    def observe_insert(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO jobs") and "Second search" in str(
            parameters
        ):
            entered.set()

    async def second_search():
        async with factory() as second:
            stored = await second.repositories.job_store.save_discovered(
                candidate_id=owner, jobs=[second_job], discovered_at=datetime.now(UTC)
            )
            await second.commit()
            return stored[0]

    event.listen(engine.sync_engine, "before_cursor_execute", observe_insert)
    task = None
    try:
        async with factory() as first:
            stored = await first.repositories.job_store.save_discovered(
                candidate_id=owner, jobs=[first_job], discovered_at=datetime.now(UTC)
            )
            await first.session.flush()
            task = asyncio.create_task(second_search())
            await asyncio.wait_for(entered.wait(), 5)
            await first.commit()
        second = await asyncio.wait_for(task, 5)
        assert second.id == stored[0].id == first_job.id
        async with factory() as check:
            rows = (
                (
                    await check.session.execute(
                        select(JobModel).where(JobModel.candidate_id == str(owner))
                    )
                )
                .scalars()
                .all()
            )
            assert len(rows) == 1 and rows[0].title == "Second search"
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", observe_insert)
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def test_rediscovery_preserves_a_decision_despite_a_stale_orm_row(engine):  # noqa: F811
    factory = factory_for(engine)
    owner = CandidateId(f"decision-race-{uuid.uuid4()}")
    job = _job(str(uuid.uuid4()))
    now = datetime.now(UTC)
    async with factory() as seed:
        await seed.repositories.job_store.save_discovered(
            candidate_id=owner, jobs=[job], discovered_at=now
        )
        await seed.commit()
    async with factory() as researcher:
        cached = (
            await researcher.session.execute(
                select(JobModel).where(JobModel.id == uuid.UUID(str(job.id)))
            )
        ).scalar_one()
        assert cached.status == "DISCOVERED"
        async with factory() as candidate:
            assert (
                await candidate.repositories.jobs.compare_and_set_status(
                    job.id,
                    candidate_id=CandidateId("another-candidate"),
                    expected=JobStatus.DISCOVERED,
                    status=JobStatus.APPLIED,
                )
                is None
            )
            changed = await candidate.repositories.jobs.compare_and_set_status(
                job.id,
                candidate_id=owner,
                expected=JobStatus.DISCOVERED,
                status=JobStatus.SHORTLISTED,
            )
            assert changed is not None
            await candidate.commit()
        refreshed = await researcher.repositories.job_store.save_discovered(
            candidate_id=owner,
            jobs=[replace(job, description="Fresh employer details")],
            discovered_at=datetime.now(UTC),
        )
        await researcher.commit()
        assert refreshed[0].status is JobStatus.SHORTLISTED
        assert refreshed[0].id == job.id and refreshed[0].discovered_at == now
        assert refreshed[0].description_text == "Fresh employer details"


@pytest.mark.parametrize(
    "competing_status", [JobStatus.DISCOVERED, JobStatus.SHORTLISTED, JobStatus.APPLIED]
)
async def test_http_shortlist_cannot_overwrite_new_details_or_a_terminal_state(
    engine,  # noqa: F811
    monkeypatch,
    competing_status,
):
    factory = factory_for(engine)
    owner = CandidateId(f"shortlist-race-{uuid.uuid4()}")
    job = _job(str(uuid.uuid4()))
    async with factory() as seed:
        await seed.repositories.job_store.save_discovered(
            candidate_id=owner, jobs=[job], discovered_at=datetime.now(UTC)
        )
        await seed.commit()
    entered, release = asyncio.Event(), asyncio.Event()
    original = SqlJobRepository.compare_and_set_status

    async def wait_before_status_write(self, *args, **kwargs):
        entered.set()
        await release.wait()
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(
        SqlJobRepository, "compare_and_set_status", wait_before_status_write
    )
    app = FastAPI()
    app.include_router(jobs.router)
    register_exception_handlers(app)
    app.dependency_overrides[jobs.get_uow] = factory
    app.dependency_overrides[get_principal] = lambda: Principal(
        candidate_id=owner, is_local=True
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = asyncio.create_task(client.post(f"/jobs/{job.id}/shortlist"))
        await asyncio.wait_for(entered.wait(), 5)
        try:
            async with factory() as writer:
                current = await writer.repositories.jobs.get(job.id, candidate_id=owner)
                await writer.repositories.jobs.upsert(
                    replace(
                        current,
                        description_text="New source details",
                        status=competing_status,
                    )
                )
                await writer.commit()
        finally:
            release.set()
        result = await response
        assert result.status_code == (
            409 if competing_status is JobStatus.APPLIED else 200
        ), result.text
    async with factory() as check:
        current = await check.repositories.jobs.get(job.id, candidate_id=owner)
        assert current.description_text == "New source details"
        assert current.status is (
            JobStatus.APPLIED
            if competing_status is JobStatus.APPLIED
            else JobStatus.SHORTLISTED
        )


async def test_native_rediscovery_keeps_a_dismissal_and_its_original_owned_id(engine):  # noqa: F811
    factory = factory_for(engine)
    owner = CandidateId(f"dismissed-search-{uuid.uuid4()}")
    principal = Principal(candidate_id=owner, is_local=True)
    app = FastAPI()
    app.state.sources = SourceRegistry()
    app.state.sources.register_job_source(Source())
    app.state.event_bus = InProcessEventBus()
    app.state.fx_provider = None
    app.include_router(jobs.router)
    register_exception_handlers(app)
    app.dependency_overrides[jobs.get_uow] = factory
    app.dependency_overrides[get_principal] = lambda: principal
    tools = AssistantTools(Request({"type": "http", "app": app}), principal, factory)
    initial = await tools.execute("search_jobs", {"query": "Python"})
    identity = initial["jobs"][0]["id"]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        dismissed = await client.post(
            f"/jobs/{identity}/not-interested", json={"reason": "Not for me"}
        )
        assert dismissed.status_code == 200, dismissed.text
        result = await tools.execute("search_jobs", {"query": "Python"})
        assert identity not in {entry["id"] for entry in result["jobs"]}
        excluded = next(
            entry for entry in result["excluded_jobs"] if entry["id"] == identity
        )
        assert "candidate_not_interested" in excluded["excluded_reasons"]
        saved = (await client.get(f"/jobs/{identity}")).json()
        assert saved["not_interested"]["reason"] == "Not for me"
        assert saved["search_review"]["excluded_reasons"] == [
            "candidate_not_interested"
        ]
