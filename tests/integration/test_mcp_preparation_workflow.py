"""Prepare-only commands use the existing engine and never open a browser or submit."""

from dataclasses import replace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker
from tests.integration.test_jobs_api import _job
from tests.unit.application.resume.test_tailoring import _document

from app.application.capabilities.delivery import OperationRunner
from app.application.capabilities.operations import OperationService, OperationState
from app.application.capabilities.preparation import PreparationCommands
from app.config.settings import McpServerSettings
from app.domain.common.ids import ApplicationId, CandidateId, ResumeId
from app.domain.ports import Principal
from app.infrastructure.application.preparation import (
    PreparationOnlyBrowser,
    build_prepare_only_engine,
)
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.repositories.sql.capability_operations import (
    SqlOperationStore,
)
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.events.bus import InProcessEventBus
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider
from app.interfaces.api.routers import mcp_facade
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.integration


async def test_prepare_only_operation_saves_review_and_cancels_without_undoing_it(
    settings, monkeypatch
):
    engine = build_engine(settings)
    owner = CandidateId(str(uuid4()))
    job = _job(owner, 1, title="Owned Engineer")
    resume = replace(_document(), id=ResumeId(str(uuid4())), candidate_id=owner)
    llm = FakeLLMProvider()
    opened = AsyncMock(
        side_effect=AssertionError("Prepare-only must never open a browser")
    )
    monkeypatch.setattr(PreparationOnlyBrowser, "open", opened)

    def factory():
        return SqlAlchemyUnitOfWork(engine=engine)

    async def build(work, posting, candidate, context):
        return await build_prepare_only_engine(
            uow=work,
            job=posting,
            candidate_id=candidate,
            llm=llm,
            events=InProcessEventBus(),
            signing_key="public-fixture-signing-key",
        )

    store = SqlOperationStore(async_sessionmaker(engine, expire_on_commit=False))
    service = OperationService(store)
    commands = PreparationCommands(
        uow_factory=factory,
        engine_factory=build,
        sources=(),
        ui_base_url="https://career.example",
    )
    runner = OperationRunner(store, commands.handlers(), principal=str(owner))
    try:
        async with factory() as uow:
            await uow.repositories.jobs.upsert(job)
            await uow.repositories.resumes.add(resume)
            await uow.commit()
        args = {"job_id": str(job.id), "resume_id": str(resume.id)}
        started, _ = await service.start(
            str(owner), "prepare_application", "same", args
        )
        assert await runner.run_once()
        prepared = await service.get(str(owner), started.id)
        assert prepared.state is OperationState.READY_FOR_REVIEW, prepared.view()
        result = prepared.result
        assert (
            result["opened_browser"] is False
            and result["approved"] is False
            and result["submitted"] is False
        )
        assert result["form_inspected"] is False
        assert (
            result["review_url"]
            == f"https://career.example/applications/{result['application_id']}"
        )
        opened.assert_not_awaited()
        assert not llm.calls
        replay, replayed = await service.start(
            str(owner), "prepare_application", "same", args
        )
        assert replayed and replay.id == started.id
        assert not await runner.run_once()
        app = FastAPI()
        app.state.settings = settings.model_copy(
            update={
                "mcp_server": McpServerSettings(
                    enabled=True,
                    scopes=["applications:read"],
                    ui_base_url="https://career.example",
                )
            }
        )
        app.include_router(mcp_facade.router, prefix="/api")
        app.dependency_overrides[get_principal] = lambda: Principal(
            owner, is_local=True
        )
        app.dependency_overrides[mcp_facade.get_uow] = factory
        app.dependency_overrides[mcp_facade.get_operation_store] = lambda: store
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/api/mcp/v1/tools/get_application_review",
                json={"arguments": {"application_id": result["application_id"]}},
            )
            assert response.json()["status"] == "succeeded", response.text
            review = response.json()["data"]
            assert review["documents"] == [
                {"resume_id": str(resume.id), "kind": "original"}
            ]
            assert (
                review["form_inspected"] is False
                and review["submission_authorized"] is False
            )
            async with factory() as uow:
                assert await uow.repositories.resumes.delete(
                    resume.id, candidate_id=owner
                )
                await uow.commit()
            expired = await client.post(
                "/api/mcp/v1/tools/get_application_review",
                json={"arguments": {"application_id": result["application_id"]}},
            )
            assert expired.json()["data"]["documents"] == []
            app.dependency_overrides[get_principal] = lambda: Principal(
                CandidateId(str(uuid4())), is_local=True
            )
            foreign = await client.post(
                "/api/mcp/v1/tools/get_application_review",
                json={"arguments": {"application_id": result["application_id"]}},
            )
            assert foreign.json()["error"]["code"] == "not_found"
        cancelled = await service.cancel(str(owner), started.id)
        assert cancelled["stopped"] is True
        async with factory() as uow:
            record = await uow.repositories.applications.get(
                ApplicationId(result["application_id"]), candidate_id=owner
            )
            assert record.status.value == "READY_FOR_REVIEW"
            assert record.mode.value == "PREPARE_ONLY" and record.submitted_at is None
    finally:
        await engine.dispose()
