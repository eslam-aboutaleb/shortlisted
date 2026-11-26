"""Salary/search filters apply before a global candidate-owned page is cut."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.domain.common.ids import CandidateId
from app.domain.ports import Principal
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.models import Job
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import jobs
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.integration


async def test_global_salary_currency_cadence_and_remote_filter(settings):
    engine = build_engine(settings)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    owner, other = str(uuid4()), str(uuid4())
    app = FastAPI()
    app.state.fx_provider = None
    register_exception_handlers(app)
    app.include_router(jobs.router, prefix="/api")
    app.dependency_overrides[get_principal] = lambda: Principal(
        CandidateId(owner), is_local=True
    )
    app.dependency_overrides[jobs.get_uow] = lambda: SqlAlchemyUnitOfWork(engine=engine)
    matching = []
    try:
        async with sessions.begin() as session:
            for index in range(65):
                job = uuid4()
                annual = 36000 if index in {45, 55, 63, 64} else 24000
                if index in {45, 55}:
                    matching.append(str(job))
                session.add(
                    Job(
                        id=job,
                        candidate_id=other if index == 64 else owner,
                        fingerprint=str(job),
                        source="fixture",
                        external_id=str(job),
                        url="https://fixture.test",
                        title=f"Engineer {index}",
                        company="Global Filter Employer",
                        company_normalized="global filter employer",
                        description_text="Synthetic",
                        discovered_at=datetime(2026, 1, 1, tzinfo=UTC)
                        + timedelta(seconds=index),
                        salary_min=annual,
                        salary_max=annual,
                        salary_currency="USD",
                        salary_period="YEAR",
                        salary_state="SALARY_KNOWN",
                        remote_type="ONSITE" if index == 63 else "REMOTE",
                    )
                )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            params = {
                "salary_amount": "3000",
                "salary_currency": "USD",
                "salary_period": "MONTH",
                "remote_type": "REMOTE",
                "limit": "1",
            }
            first = await client.get("/api/jobs", params=params)
            assert first.status_code == 200, first.text
            payload = first.json()
            assert payload["items"][0]["id"] == matching[0]
            assert (
                payload["items"][0]["salary_comparison"]["classification"]
                == "PASSES_CONFIRMED"
            )
            params["cursor"] = payload["next_cursor"]
            second = (await client.get("/api/jobs", params=params)).json()
            assert [item["id"] for item in second["items"]] == [matching[1]]
            assert second["has_more"] is False
            changed = await client.get(
                "/api/jobs", params={**params, "salary_currency": "EGP"}
            )
            assert changed.status_code == 422
            query = await client.get(
                "/api/jobs", params={"search": "Engineer 55", "remote_type": "REMOTE"}
            )
            assert [item["id"] for item in query.json()["items"]] == [matching[1]]
            assert (
                await client.get("/api/jobs", params={"salary_amount": "-1"})
            ).status_code == 422
    finally:
        await engine.dispose()
