"""Owned SQL evidence is globally filtered and invalidated by country/text/age."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker
from tests.fixtures.remote_job_seed import CASES, values_for

from app.domain.common.ids import CandidateId
from app.domain.ports import Principal
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.models import Job
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import jobs
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.integration


async def test_residence_scope_policy_paging_and_invalidation(settings):
    engine = build_engine(settings)
    owner, other = str(uuid4()), str(uuid4())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(jobs.router, prefix="/api")
    app.dependency_overrides[get_principal] = lambda: Principal(
        CandidateId(owner), is_local=True
    )
    app.dependency_overrides[jobs.get_uow] = lambda: SqlAlchemyUnitOfWork(engine=engine)
    rows = [values_for(case, candidate_id=owner) for case in CASES]
    try:
        async with sessions.begin() as session:
            session.add_all([Job(**row) for row in rows])
            session.add(Job(**values_for(CASES[1], candidate_id=other)))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            params = {
                "eligibility_country": "EG",
                "eligibility_policy": "STRICT_VERIFIED",
                "limit": 1,
            }
            seen, cursor = [], None
            while True:
                page = (
                    await client.get(
                        "/api/jobs",
                        params={**params, **({"cursor": cursor} if cursor else {})},
                    )
                ).json()
                seen.extend(item["title"][:3] for item in page["items"])
                if not page["has_more"]:
                    break
                cursor = page["next_cursor"]
            assert set(seen) == {"E02", "E03", "E10"}
            assert (
                await client.get(
                    "/api/jobs",
                    params={**params, "cursor": cursor, "eligibility_country": "DE"},
                )
            ).status_code == 422
            germany = (
                await client.get(
                    "/api/jobs",
                    params={**params, "limit": 50, "eligibility_country": "DE"},
                )
            ).json()
            assert {item["title"][:3] for item in germany["items"]} == {
                "E02",
                "E03",
                "E07",
            }
            review = (
                await client.get("/api/jobs", params={"eligibility_country": "EG"})
            ).json()
            assert len(review["items"]) == 8
            assert (
                next(i for i in review["items"] if i["title"].startswith("E06"))[
                    "remote_eligibility"
                ]["status"]
                == "CONFLICT"
            )
            async with sessions.begin() as session:
                await session.execute(
                    update(Job)
                    .where(Job.id == rows[1]["id"])
                    .values(description_text="Changed posting")
                )
                old = values_for(
                    CASES[2],
                    candidate_id=owner,
                    now=datetime.now(UTC) - timedelta(days=2),
                )
                await session.execute(
                    update(Job)
                    .where(Job.id == rows[2]["id"])
                    .values(raw_source_data=old["raw_source_data"])
                )
            after = (
                await client.get("/api/jobs", params={**params, "limit": 50})
            ).json()
            assert [item["title"][:3] for item in after["items"]] == ["E10"]
            assert (
                await client.get("/api/jobs", params={"eligibility_country": "ZZ"})
            ).status_code == 422
    finally:
        await engine.dispose()


async def test_strict_saved_policy_blocks_unknown_even_with_high_fit(settings):
    from app.domain.common.errors import NeedsUserActionError
    from app.domain.job.remote_eligibility import EligibilityPolicy
    from app.domain.job_search.preferences import SearchPreferences
    from app.infrastructure.db.mappers.job import record_to_job
    from app.interfaces.api.submission_policy import enforce_saved_exclusions

    engine = build_engine(settings)
    owner = CandidateId(str(uuid4()))
    try:
        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            await uow.repositories.settings.update(
                owner,
                SearchPreferences(
                    eligibility_country="EG",
                    eligibility_policy=EligibilityPolicy.STRICT_VERIFIED,
                ),
                0,
            )
            await uow.commit()
            from tests.unit.application.job.test_discovery import _raw_job

            from app.application.job.discovery import normalize_raw_job
            from app.domain.common.clock import UuidGenerator
            from app.infrastructure.db.mappers.job import job_to_record

            job = normalize_raw_job(
                _raw_job(description_html="Remote, CET overlap"),
                id_generator=UuidGenerator(),
            )
            record = job_to_record(
                job, candidate_id=owner, discovered_at=datetime.now(UTC)
            )
            # A fit score is deliberately not an input to the eligibility guard.
            stored = await uow.repositories.jobs.upsert(record)
            with pytest.raises(NeedsUserActionError) as blocked:
                await enforce_saved_exclusions(
                    record_to_job(stored), candidate_id=owner, uow=uow
                )
            assert blocked.value.details["remote_eligibility"]["status"] == "UNKNOWN"
    finally:
        await engine.dispose()
