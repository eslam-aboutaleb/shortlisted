"""The deterministic apply path through the real facade.

These tests cover what is true without driving a browser: the catalog and
its scopes, the argument refusals that happen before anything queues, the
answer round-trip that stores the caller's words as the candidate's own,
and the acceptance of the queued open command (submit is locked off over
MCP). The browser legs of the journey - open, fill, preview, the click
itself - are covered by the live end-to-end run, not mocked here.
"""

from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete as sql_delete
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.application.application.runs import RunRegistry
from app.application.capabilities.external import TOOLS_BY_NAME
from app.config.settings import McpServerSettings
from app.domain.common.ids import ApplicationId, CandidateId, JobId
from app.domain.ports import (
    ApplicationRecord,
    ApplicationStatus,
    JobRecord,
    OperationMode,
    Principal,
)
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.models import (
    CapabilityOperation,
    CapabilityOperationKey,
    McpOperationAudit,
)
from app.infrastructure.db.repositories.sql.capability_operations import SqlOperationStore
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.routers import connections, mcp_facade
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.integration

SCOPES = [
    "applications:read",
    "applications:write",
    "applications:submit",
    "browser:write",
    "operations:read",
]


def _job(owner: CandidateId) -> JobRecord:
    return JobRecord(
        id=JobId(str(uuid4())),
        candidate_id=owner,
        fingerprint=f"fp-{uuid4().hex}",
        source="greenhouse",
        external_id=f"ext-{uuid4().hex[:8]}",
        url="https://boards.example.test/jobs/1",
        apply_url="https://boards.example.test/jobs/1/apply",
        title="AI Engineer",
        company="Example Labs",
        company_normalized="example labs",
        discovered_at=datetime.now(UTC),
        description_text="Build applied AI systems.",
        requirements=("Python",),
    )


def _record(owner: CandidateId, job_id: JobId, *, mode: OperationMode) -> ApplicationRecord:
    now = datetime.now(UTC)
    return ApplicationRecord(
        id=ApplicationId(str(uuid4())),
        candidate_id=owner,
        job_id=job_id,
        status=ApplicationStatus.READY_FOR_REVIEW,
        mode=mode,
        idempotency_key=f"idem-{uuid4().hex[:8]}",
        attempt=1,
        submission_token=f"token-{uuid4().hex[:8]}",
        created_at=now,
        updated_at=now,
    )


def _app(
    settings, owner: CandidateId, *, browser_enabled: bool = True, autopilot: bool = False
) -> FastAPI:
    engine = build_engine(settings)
    store = SqlOperationStore(async_sessionmaker(engine, expire_on_commit=False))
    app = FastAPI()
    app.state.settings = settings.model_copy(
        update={
            "mcp_server": McpServerSettings(
                enabled=True,
                browser_enabled=browser_enabled,
                scopes=list(SCOPES),
            ),
            "autopilot": settings.autopilot.model_copy(update={"enabled": autopilot}),
        }
    )
    app.state.run_registry = RunRegistry()
    app.include_router(mcp_facade.router, prefix="/api")
    app.include_router(connections.router, prefix="/api")
    app.dependency_overrides[get_principal] = lambda: Principal(owner, is_local=True)
    app.dependency_overrides[mcp_facade.get_uow] = lambda: SqlAlchemyUnitOfWork(engine=engine)
    app.dependency_overrides[connections.get_uow] = lambda: SqlAlchemyUnitOfWork(engine=engine)
    app.dependency_overrides[mcp_facade.get_operation_store] = lambda: store
    app.state.test_engine = engine
    return app


async def test_catalog_scopes_and_browser_gating(settings):
    """The new tools are scoped, and the browser pair mirrors fill_application."""
    owner = CandidateId(str(uuid4()))
    app = _app(settings, owner)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            tools = {t["name"]: t for t in (await client.get("/api/mcp/v1/tools")).json()["tools"]}
            for name in (
                "list_application_answers",
                "answer_application",
                "get_application_preview",
                "get_application_confirmation",
            ):
                assert name in tools, name
            assert tools["answer_application"]["required_scope"] == "applications:write"
            assert TOOLS_BY_NAME["open_application"].required_scope == "applications:write"
            assert TOOLS_BY_NAME["submit_application"].required_scope == "applications:submit"
            # open_application stands or hides with fill_application: same
            # provider requirement, same fail-closed rule.
            assert ("open_application" in tools) == ("fill_application" in tools)
            # With autopilot off the submit scope is locked off even when the
            # configuration lists it, so the tool is never offered.
            assert "submit_application" not in tools

    finally:
        await app.state.test_engine.dispose()


async def test_submit_is_offered_only_while_autopilot_is_enabled(settings):
    owner = CandidateId(str(uuid4()))
    app = _app(settings, owner, autopilot=True)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            tools = {t["name"]: t for t in (await client.get("/api/mcp/v1/tools")).json()["tools"]}
            assert tools["submit_application"]["required_scope"] == "applications:submit"
    finally:
        await app.state.test_engine.dispose()


async def test_the_worker_refuses_a_queued_submit_unless_autopilot_is_enabled(settings):
    from datetime import timedelta

    from app.application.capabilities.external import ErrorCode, ToolError
    from app.application.capabilities.operations import OperationRecord, OperationState
    from app.workers.mcp_operations import require_authority

    now = datetime.now(UTC)
    record = OperationRecord(
        id=f"op-{uuid4().hex[:8]}",
        principal=str(CandidateId(str(uuid4()))),
        tool="submit_application",
        idempotency_key=f"idem-{uuid4().hex[:8]}",
        input_hash="x",
        state=OperationState.QUEUED,
        created_at=now,
        updated_at=now,
        expires_at=now + timedelta(hours=1),
    )
    config = McpServerSettings(enabled=True, browser_enabled=True)

    async def attempt(autopilot: bool) -> None:
        await require_authority(
            record,
            settings.model_copy(
                update={
                    "mcp_server": config,
                    "autopilot": settings.autopilot.model_copy(update={"enabled": autopilot}),
                }
            ),
        )

    with pytest.raises(ToolError) as refused:
        await attempt(False)
    assert refused.value.code is ErrorCode.POLICY_BLOCKED
    await attempt(True)


async def test_argument_refusals_happen_before_anything_queues(settings):
    """An unknown mode and an empty answer set never queue; submit is not offered at all."""
    owner = CandidateId(str(uuid4()))
    app = _app(settings, owner)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:

            async def call(tool, arguments):
                return (
                    await client.post(f"/api/mcp/v1/tools/{tool}", json={"arguments": arguments})
                ).json()

            locked = await call(
                "submit_application",
                {
                    "idempotency_key": "a",
                    "application_id": str(uuid4()),
                    "confirm": True,
                    "preview_token": "x",
                },
            )
            assert locked["error"]["code"] == "not_found", locked
            bad_mode = await call(
                "open_application",
                {"idempotency_key": "a", "job_id": str(uuid4()), "mode": "yolo"},
            )
            assert bad_mode["error"]["code"] == "invalid_arguments"
            empty = await call(
                "answer_application", {"application_id": str(uuid4()), "answers": {}}
            )
            assert empty["error"]["code"] == "invalid_arguments"
    finally:
        await app.state.test_engine.dispose()


async def test_answers_roundtrip_and_confirmation(settings):
    """The caller's answers persist as MANUAL/edited_by_user, and read back."""
    owner = CandidateId(str(uuid4()))
    app = _app(settings, owner)
    engine = app.state.test_engine
    job = _job(owner)
    record = _record(owner, job.id, mode=OperationMode.REVIEW_AND_SUBMIT)
    async with SqlAlchemyUnitOfWork(engine=engine) as uow:
        await uow.repositories.jobs.upsert(job)
        await uow.repositories.applications.create(record)
        await uow.commit()
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:

            async def call(tool, arguments):
                return (
                    await client.post(f"/api/mcp/v1/tools/{tool}", json={"arguments": arguments})
                ).json()

            answered = await call(
                "answer_application",
                {
                    "application_id": str(record.id),
                    "answers": {"salary": "150000", "start_date": "2026-12-01"},
                },
            )
            by_field = {row["field_id"]: row for row in answered["data"]["answers"]}
            assert by_field["salary"]["value"] == "150000"
            assert by_field["salary"]["origin"] == "MANUAL"
            assert by_field["salary"]["edited_by_user"] is True
            listed = await call("list_application_answers", {"application_id": str(record.id)})
            assert {row["field_id"] for row in listed["data"]["answers"]} == {
                "salary",
                "start_date",
            }
            confirmation = await call(
                "get_application_confirmation", {"application_id": str(record.id)}
            )
            assert confirmation["data"]["status"] == "READY_FOR_REVIEW"
            assert confirmation["data"]["submitted"] is False
            assert confirmation["data"]["confirmation"] is None
            missing = str(uuid4())
            for tool in (
                "list_application_answers",
                "get_application_confirmation",
            ):
                assert (await call(tool, {"application_id": missing}))["error"][
                    "code"
                ] == "not_found"
            assert (
                await call(
                    "answer_application",
                    {"application_id": missing, "answers": {"x": "y"}},
                )
            )["error"]["code"] == "not_found"
            # No live run is held for this application, so the preview is an
            # honest ask to fill first, never a fabricated snapshot.
            preview = await call("get_application_preview", {"application_id": str(record.id)})
            assert preview["error"]["code"] == "user_action_required"
    finally:
        await engine.dispose()


async def test_open_and_submit_queue_acceptance(settings):
    """Both browser commands queue durably; replay answers the first acceptance."""
    owner = CandidateId(str(uuid4()))
    app = _app(settings, owner)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:

            async def call(tool, arguments):
                return (
                    await client.post(f"/api/mcp/v1/tools/{tool}", json={"arguments": arguments})
                ).json()

            job_id = str(uuid4())
            args = {"idempotency_key": "open-1", "job_id": job_id, "mode": "review_and_submit"}
            opened = await call("open_application", args)
            assert opened["status"] == "accepted" and opened["operation_id"], opened
            replay = await call("open_application", args)
            assert replay["operation_id"] == opened["operation_id"]
            assert replay["data"]["replayed"] is True
            # The same key naming a different job is a different request
            # wearing a used key: refused, never answered.
            conflict = await call(
                "open_application",
                {"idempotency_key": "open-1", "job_id": str(uuid4()), "mode": "fill_only"},
            )
            assert conflict["error"]["code"] == "conflict", conflict
            # This suite shares one database, and a queued op is durable
            # redelivery by design: a later test's consumer claims the
            # oldest queued op first, so an acceptance that only proves
            # queueing must also clear what it queued, or a test three
            # files away inherits these two.
            queued_ids = [opened["operation_id"]]
            async with app.state.test_engine.begin() as conn:
                await conn.execute(
                    sql_delete(McpOperationAudit).where(
                        McpOperationAudit.operation_id.in_(queued_ids)
                    )
                )
                await conn.execute(
                    sql_delete(CapabilityOperationKey).where(
                        CapabilityOperationKey.operation_id.in_(queued_ids)
                    )
                )
                await conn.execute(
                    sql_delete(CapabilityOperation).where(CapabilityOperation.id.in_(queued_ids))
                )
    finally:
        await app.state.test_engine.dispose()


async def test_browser_commands_refused_when_browser_disabled(settings):
    """A queued browser command with the browser disabled is blocked at the gate."""
    from datetime import timedelta

    from app.application.capabilities.external import ErrorCode, ToolError
    from app.application.capabilities.operations import OperationRecord, OperationState
    from app.workers.mcp_operations import require_authority

    config = McpServerSettings(
        enabled=True,
        browser_enabled=False,
        scopes=list(SCOPES),
    )
    now = datetime.now(UTC)
    for tool in ("open_application", "submit_application"):
        record = OperationRecord(
            id=f"op-{uuid4().hex[:8]}",
            principal=str(CandidateId(str(uuid4()))),
            tool=tool,
            idempotency_key=f"idem-{uuid4().hex[:8]}",
            input_hash="x",
            state=OperationState.QUEUED,
            created_at=now,
            updated_at=now,
            expires_at=now + timedelta(hours=1),
        )
        try:
            await require_authority(record, settings.model_copy(update={"mcp_server": config}))
        except ToolError as exc:
            assert exc.code is ErrorCode.POLICY_BLOCKED, exc
        else:
            raise AssertionError(f"{tool} was not blocked with the browser disabled")
