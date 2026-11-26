"""Owned, bounded list projection: creating an application is not submitting it."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.domain.common.ids import CandidateId
from app.domain.ports import Principal
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.models import Application, Job
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.routers import applications
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.integration


async def test_created_is_not_submitted_and_owned_projection_has_no_n_plus_one(
    settings,
):
    engine = build_engine(settings)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    candidate, other = str(uuid4()), str(uuid4())
    created = datetime(2026, 10, 3, 10, tzinfo=UTC)
    confirmed = created + timedelta(days=1)
    app = FastAPI()
    from app.interfaces.api.middleware.errors import register_exception_handlers

    register_exception_handlers(app)
    app.include_router(applications.router, prefix="/api")
    app.dependency_overrides[get_principal] = lambda: Principal(
        CandidateId(candidate), is_local=True
    )
    app.dependency_overrides[applications.get_uow] = lambda: SqlAlchemyUnitOfWork(
        engine=engine
    )
    ids, job_ids = [], []
    foreign_application = uuid4()
    try:
        async with sessions.begin() as session:
            for index in range(95):
                job, application = uuid4(), uuid4()
                ids.append(str(application))
                job_ids.append(str(job))
                session.add(
                    Job(
                        id=job,
                        candidate_id=other if index == 49 else candidate,
                        fingerprint=str(job),
                        source="fixture",
                        external_id=str(job),
                        url="https://fixture.test",
                        title=f"Engineer {index}",
                        company="Example Labs",
                        company_normalized="example labs",
                        description_text="Synthetic posting",
                    )
                )
                await session.flush()
                receipt = {
                    "captured_at": confirmed.isoformat(),
                    "url": "https://fixture.test/thanks",
                    "text": "Application received",
                    "screenshot": "fixture-evidence",
                }
                session.add(
                    Application(
                        id=application,
                        candidate_id=candidate,
                        job_id=job,
                        idempotency_key=str(application),
                        mode="REVIEW_AND_SUBMIT",
                        created_at=created,
                        updated_at=confirmed - timedelta(days=index),
                        status="SUBMITTED"
                        if index in {1, 2}
                        else "SUBMISSION_UNCERTAIN"
                        if index == 3
                        else "BLOCKED"
                        if index == 94
                        else "READY_FOR_REVIEW",
                        submitted_at=created if index in {1, 2, 3} else None,
                        confirmation_evidence=receipt if index == 1 else None,
                    )
                )
            session.add(
                Application(
                    id=foreign_application,
                    candidate_id=other,
                    job_id=UUID(job_ids[49]),
                    idempotency_key=str(foreign_application),
                    status="READY_FOR_REVIEW",
                )
            )
        queries = []

        def count_queries(
            _connection, _cursor, statement, _parameters, _context, _many
        ):
            if statement.lstrip().upper().startswith("SELECT"):
                queries.append(statement)

        event.listen(engine.sync_engine, "before_cursor_execute", count_queries)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get("/api/applications?limit=100")
            assert response.status_code == 200
            items = {item["id"]: item for item in response.json()["items"]}
            assert len(items) == 95
            assert items[ids[0]]["submitted_at"] is None
            assert datetime.fromisoformat(items[ids[1]]["submitted_at"]) == confirmed
            assert items[ids[2]]["submitted_at"] is None
            assert items[ids[2]]["stage"] == "SUBMISSION_UNCERTAIN"
            assert items[ids[3]]["submitted_at"] is None
            assert items[ids[0]]["job_title"] == "Engineer 0"
            assert items[ids[0]]["company"] == "Example Labs"
            assert items[ids[49]]["job_title"] is None
            assert items[ids[49]]["company"] is None
            assert len(queries) <= 2
            for sort in ["attention", "activity", "submitted"]:
                found, cursor = [], None
                while True:
                    params = {"sort": sort, "limit": 7}
                    if cursor:
                        params["cursor"] = cursor
                    page = (await client.get("/api/applications", params=params)).json()
                    found.extend(item["id"] for item in page["items"])
                    if not page["has_more"]:
                        break
                    cursor = page["next_cursor"]
                assert len(found) == len(set(found)) == 95
                if sort == "submitted":
                    assert found[0] == ids[1]
            ready_ids, position = [], None
            while True:
                query = {"status": "READY_FOR_REVIEW", "limit": 10}
                if position:
                    query["cursor"] = position
                result = (await client.get("/api/applications", params=query)).json()
                ready_ids.extend(item["id"] for item in result["items"])
                if not result["has_more"]:
                    break
                position = result["next_cursor"]
            assert set(ready_ids) == set(ids) - {ids[i] for i in [1, 2, 3, 94]}
            assert len(ready_ids) == len(set(ready_ids))
            assert (
                await client.get(
                    "/api/applications", params={"company": "Other employer"}
                )
            ).json()["items"] == []
            first_page = (
                await client.get("/api/applications?limit=10&sort=attention")
            ).json()
            assert ids[94] not in [item["id"] for item in first_page["items"]]
            new_id = uuid4()
            async with sessions.begin() as session:
                session.add(
                    Application(
                        id=new_id,
                        candidate_id=candidate,
                        job_id=UUID(job_ids[0]),
                        idempotency_key=str(new_id),
                        status="READY_FOR_REVIEW",
                        updated_at=datetime.now(UTC),
                    )
                )
            after_insert = [item["id"] for item in first_page["items"]]
            cursor = first_page["next_cursor"]
            while cursor:
                result = (
                    await client.get(
                        "/api/applications", params={"cursor": cursor, "limit": 10}
                    )
                ).json()
                after_insert.extend(item["id"] for item in result["items"])
                cursor = result["next_cursor"] if result["has_more"] else None
            assert set(after_insert) == set(ids)
            assert len(after_insert) == len(set(after_insert))
            blocked = (
                await client.get("/api/applications?status=BLOCKED&limit=10")
            ).json()
            assert [item["id"] for item in blocked["items"]] == [ids[94]]
            assert blocked["count_available"] is False
            changed = await client.get(
                "/api/applications",
                params={
                    "status": "BLOCKED",
                    "cursor": first_page["next_cursor"],
                },
            )
            assert changed.status_code == 422
            linked = (
                await client.get(
                    "/api/applications", params={"job_id": job_ids[94], "limit": 1}
                )
            ).json()
            assert linked["items"][0]["id"] == ids[94]
            forbidden_job = (
                await client.get("/api/applications", params={"job_id": job_ids[49]})
            ).json()
            assert forbidden_job["items"] == []
            receipt = await client.get(f"/api/applications/{ids[1]}/confirmation")
            assert receipt.status_code == 200
            assert datetime.fromisoformat(receipt.json()["captured_at"]) == confirmed
            assert (
                await client.get(f"/api/applications/{ids[2]}/confirmation")
            ).status_code == 409
            from app.domain.ports import ApplicationStatus
            from app.interfaces.api.routers.dashboard import _count_applications

            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                assert (
                    await _count_applications(
                        uow, CandidateId(candidate), [ApplicationStatus.SUBMITTED]
                    )
                    == 1
                )
            app.dependency_overrides[get_principal] = lambda: Principal(
                CandidateId(other), is_local=True
            )
            assert (
                await client.get(f"/api/applications/{ids[1]}/confirmation")
            ).status_code == 404
            other_list = (
                await client.get("/api/applications?status=READY_FOR_REVIEW")
            ).json()
            assert [item["id"] for item in other_list["items"]] == [
                str(foreign_application)
            ]
    finally:
        await engine.dispose()
