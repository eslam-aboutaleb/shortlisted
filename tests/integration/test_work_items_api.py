"""Current durable interventions survive reload, paginate globally and clear on resolution."""

from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.application.application.runs import RunRegistry
from app.domain.common.ids import CandidateId
from app.domain.ports import Principal
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.models import (
    Application,
    ApplicationAnswer,
    BrowserSession,
    Job,
)
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import applications as applications_router
from app.interfaces.api.routers import jobs, work_items
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.integration


async def test_owned_current_interventions_count_page_deduplicate_and_resolve(settings):
    engine = build_engine(settings)
    owner, other = str(uuid4()), str(uuid4())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(work_items.router, prefix="/api")
    app.include_router(applications_router.router, prefix="/api")
    app.state.run_registry = RunRegistry()
    app.dependency_overrides[get_principal] = lambda: Principal(
        CandidateId(owner), is_local=True
    )
    app.dependency_overrides[jobs.get_uow] = lambda: SqlAlchemyUnitOfWork(engine=engine)
    app.dependency_overrides[applications_router.get_uow] = lambda: (
        SqlAlchemyUnitOfWork(engine=engine)
    )
    applications = [uuid4() for _ in range(8)]
    answer_id = uuid4()
    try:
        async with sessions.begin() as session:
            for i, identity in enumerate(applications):
                candidate = other if i == 7 else owner
                job_id = uuid4()
                session.add(
                    Job(
                        id=job_id,
                        candidate_id=candidate,
                        fingerprint=str(job_id),
                        source="work_fixture",
                        external_id=str(job_id),
                        url="https://employer.test/1",
                        title="Engineer",
                        company="Work Fixture Employer",
                        company_normalized="workfixture",
                        description_text="Synthetic",
                    )
                )
                await session.flush()
                session.add(
                    Application(
                        id=identity,
                        candidate_id=candidate,
                        job_id=job_id,
                        status=[
                            "PREPARING",
                            "PREPARING",
                            "READY_FOR_REVIEW",
                            "SUBMISSION_UNCERTAIN",
                            "FAILED",
                            "PREPARING",
                            "SUBMITTED",
                            "READY_FOR_REVIEW",
                        ][i],
                        mode="REVIEW_AND_SUBMIT",
                        idempotency_key=str(identity),
                    )
                )
            await session.flush()
            session.add(
                ApplicationAnswer(
                    id=answer_id,
                    candidate_id=owner,
                    application_id=applications[0],
                    field_id="notice",
                    question_type="TEXT",
                    question_text="Notice period",
                    normalized_question="noticeperiod",
                    needs_user_input=True,
                )
            )
            session.add(
                BrowserSession(
                    id=uuid4(),
                    candidate_id=owner,
                    application_id=applications[1],
                    target_host="employer.test",
                    checkpoint={
                        "phase": "PAUSED",
                        "intervention_reason": "OTP_REQUIRED",
                    },
                )
            )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            first = await client.get("/api/work-items", params={"limit": 2})
            assert first.status_code == 200, first.text
            assert first.json()["open_count"] == 6
            assert len(first.json()["items"]) == 2
            cursor = first.json()["next_cursor"]
            identities = {item["id"] for item in first.json()["items"]}
            while cursor:
                page = (
                    await client.get(
                        "/api/work-items", params={"limit": 2, "cursor": cursor}
                    )
                ).json()
                identities.update(item["id"] for item in page["items"])
                assert page["open_count"] == 6
                cursor = page["next_cursor"]
            assert len(identities) == 6
            repeated = (await client.get("/api/work-items")).json()
            assert {item["id"] for item in repeated["items"]} == identities
            assert {item["kind"] for item in repeated["items"]} == {
                "NEEDS_ANSWER",
                "REQUIRES_BROWSER_TAKEOVER",
                "REVIEW_READY",
                "SUBMISSION_UNCERTAIN",
                "RUN_FAILED",
            }
            answer = next(
                item for item in repeated["items"] if item["kind"] == "NEEDS_ANSWER"
            )
            assert (
                answer["action_url"]
                == f"/applications/{applications[0]}/review?field_id=notice"
            )
            patched = await client.patch(
                f"/api/applications/{applications[0]}/answers/{answer_id}",
                json={"value": "Two weeks"},
            )
            assert patched.status_code == 200, patched.text
            assert patched.json()["needs_user_input"] is False
            # Legacy writes left this flag true after a manual answer. The
            # projection must not resurrect an already answered intervention.
            async with sessions.begin() as session:
                await session.execute(
                    update(ApplicationAnswer)
                    .where(ApplicationAnswer.id == answer_id)
                    .values(needs_user_input=True)
                )
            resolved = (await client.get("/api/work-items")).json()
            assert resolved["open_count"] == 5
            assert answer["id"] not in {item["id"] for item in resolved["items"]}
            app.dependency_overrides[get_principal] = lambda: Principal(
                CandidateId(other), is_local=True
            )
            assert (await client.get("/api/work-items")).json()["open_count"] == 1
            assert (
                await client.get(f"/api/applications/{applications[0]}")
            ).status_code == 404
            assert (
                await client.get(
                    "/api/work-items", params={"cursor": first.json()["next_cursor"]}
                )
            ).status_code == 422
    finally:
        await engine.dispose()
