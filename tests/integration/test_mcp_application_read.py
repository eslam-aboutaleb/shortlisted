"""REST and MCP share SQL-owned application reads without submission credentials."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from tests.integration.test_jobs_api import _job

from app.config.settings import McpServerSettings
from app.domain.common.ids import ApplicationId, CandidateId
from app.domain.ports import (
    ApplicationRecord,
    ApplicationStatus,
    OperationMode,
    Principal,
)
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import applications, mcp_facade
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.integration


async def test_application_reads_share_owned_pages_and_bound_review_projection(
    settings,
):
    owner, other = CandidateId(str(uuid4())), CandidateId(str(uuid4()))
    engine = build_engine(settings)

    def factory():
        return SqlAlchemyUnitOfWork(engine=engine)

    app = FastAPI()
    register_exception_handlers(app)
    app.state.settings = settings.model_copy(
        update={
            "mcp_server": McpServerSettings(
                enabled=True,
                scopes=["applications:read"],
                ui_base_url="https://career.example/work",
            )
        }
    )
    app.include_router(applications.router, prefix="/api")
    app.include_router(mcp_facade.router, prefix="/api")
    app.dependency_overrides[get_principal] = lambda: Principal(owner, is_local=True)
    app.dependency_overrides[applications.get_uow] = factory
    app.dependency_overrides[mcp_facade.get_uow] = factory
    records = []
    try:
        async with factory() as uow:
            for index, candidate in enumerate([owner, owner, owner, other]):
                job = _job(candidate, index, title=f"Fixture Engineer {index}")
                await uow.repositories.jobs.upsert(job)
                now = datetime.now(UTC) + timedelta(seconds=index)
                record = ApplicationRecord(
                    id=ApplicationId(str(uuid4())),
                    candidate_id=candidate,
                    job_id=job.id,
                    status=ApplicationStatus.DISCOVERED,
                    mode=OperationMode.PREPARE_ONLY,
                    idempotency_key=str(uuid4()),
                    attempt=1,
                    submission_token="private-submit-token",
                    created_at=now,
                    updated_at=now,
                    blocked_reason="private-provider-error",
                )
                records.append(await uow.repositories.applications.create(record))
            await uow.commit()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            rest = (await client.get("/api/applications")).json()
            expected = [item["id"] for item in rest["items"]]
            assert set(expected) == {str(r.id) for r in records[:3]}
            seen, cursor = [], None
            for _ in range(3):
                args = {"limit": 1, **({"cursor": cursor} if cursor else {})}
                response = await client.post(
                    "/api/mcp/v1/tools/list_applications", json={"arguments": args}
                )
                assert response.json()["status"] == "succeeded", response.text
                data = response.json()["data"]
                seen.extend(item["id"] for item in data["applications"])
                cursor = data["next_cursor"]
                assert "private-submit-token" not in response.text
                assert "private-provider-error" not in response.text
                item = data["applications"][0]
                assert (
                    item["review_url"]
                    == f"https://career.example/work/applications/{item['id']}"
                )
                if cursor:
                    rest_page = (
                        await client.get(
                            "/api/applications", params={"cursor": cursor, "limit": 1}
                        )
                    ).json()
                    assert rest_page["items"][0]["id"] == expected[len(seen)]
            assert seen == expected and cursor is None
            for identity in [str(records[-1].id), str(uuid4())]:
                response = await client.post(
                    "/api/mcp/v1/tools/inspect_application",
                    json={"arguments": {"application_id": identity}},
                )
                assert response.json()["error"]["code"] == "not_found"
    finally:
        await engine.dispose()
