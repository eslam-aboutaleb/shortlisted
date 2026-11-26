"""Durable resume work uses owned records, real evidence validation and artifact versions."""

from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker
from tests.integration.test_jobs_api import _job
from tests.unit.application.resume.test_render import (
    _FakeRenderer,
    _FakeStorage,
    _FakeValidator,
)
from tests.unit.application.resume.test_tailoring import _CV_TEXT, _document

from app.application.capabilities.delivery import OperationRunner
from app.application.capabilities.operations import OperationService, OperationState
from app.application.capabilities.resumes import ResumeCommands
from app.domain.common.ids import CandidateId, ResumeId
from app.domain.resume import extract_blocks
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.repositories.sql.capability_operations import (
    SqlOperationStore,
)
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider

pytestmark = pytest.mark.integration


async def test_resume_commands_validate_ownership_replay_and_preserve_original(
    settings,
):
    engine = build_engine(settings)
    owner = CandidateId(str(uuid4()))
    resume = replace(_document(), id=ResumeId(str(uuid4())), candidate_id=owner)
    job = replace(
        _job(owner, 1, title="Python Engineer"),
        requirements=("Python",),
        preferred_requirements=(),
        skills=(),
    )

    def factory():
        return SqlAlchemyUnitOfWork(engine=engine)

    store = SqlOperationStore(async_sessionmaker(engine, expire_on_commit=False))
    service = OperationService(store)
    llm = FakeLLMProvider(
        default_response={
            "assessments": [
                {
                    "requirement_id": "required-1",
                    "status": "supported",
                    "evidence_quote": "Python",
                },
            ]
        }
    )
    renderer, storage = _FakeRenderer(), _FakeStorage()
    commands = ResumeCommands(
        uow_factory=factory,
        llm=llm,
        storage=storage,
        renderer=renderer,
        validator=_FakeValidator(),
    )
    runner = OperationRunner(store, commands.handlers(), principal=str(owner))
    try:
        async with factory() as uow:
            await uow.repositories.resumes.add(resume)
            await uow.repositories.jobs.upsert(job)
            await uow.commit()
        args = {"resume_id": str(resume.id), "job_id": str(job.id)}
        rating, _ = await service.start(str(owner), "rate_resume", "rate", args)
        assert await runner.run_once()
        rated = await service.get(str(owner), rating.id)
        assert rated.state is OperationState.SUCCEEDED, rated.view()
        assert rated.result["score"] == 100
        assert "evidence_quote" not in str(rated.view())
        calls = len(llm.calls)
        await service.start(str(owner), "rate_resume", "rate", args)
        assert not await runner.run_once() and len(llm.calls) == calls
        block = extract_blocks(_CV_TEXT)[0]
        llm.when(purpose="tailoring").returns(
            {
                "rationale": "Reorder existing evidence only.",
                "operations": [
                    {
                        "type": "reword",
                        "block_id": block.id,
                        "replacement_text": block.text,
                    },
                ],
            }
        )
        tailored, _ = await service.start(str(owner), "tailor_resume", "tailor", args)
        assert await runner.run_once()
        result = await service.get(str(owner), tailored.id)
        assert result.state is OperationState.SUCCEEDED, result.view()
        artifact = result.result["artifact"]
        assert artifact["parent_resume_id"] == str(resume.id)
        async with factory() as uow:
            original = await uow.repositories.resumes.get(resume.id, candidate_id=owner)
            saved = await uow.repositories.resumes.get(
                ResumeId(artifact["resume_id"]), candidate_id=owner
            )
            assert original.text == _CV_TEXT and saved.id != original.id
            assert (
                await uow.repositories.resumes.get(
                    saved.id, candidate_id=CandidateId(str(uuid4()))
                )
                is None
            )
        assert storage.objects and renderer.calls
        calls = len(llm.calls)
        foreign, _ = await service.start(
            str(owner),
            "rate_resume",
            "foreign",
            {
                "resume_id": str(uuid4()),
                "job_id": str(job.id),
            },
        )
        assert await runner.run_once()
        denied = await service.get(str(owner), foreign.id)
        assert denied.result["error"]["code"] == "not_found"
        assert len(llm.calls) == calls
        llm.when(purpose="tailoring").returns(
            {
                "rationale": "Unsupported numeric change",
                "operations": [
                    {
                        "type": "reword",
                        "block_id": block.id,
                        "replacement_text": block.text.replace("5 years", "50 years"),
                    },
                ],
            }
        )
        unsafe, _ = await service.start(str(owner), "tailor_resume", "unsafe", args)
        assert await runner.run_once()
        refused = await service.get(str(owner), unsafe.id)
        assert (
            refused.state is OperationState.FAILED
            and refused.result["error"]["code"] == "policy_blocked"
        )
        async with factory() as uow:
            assert (
                await uow.repositories.resumes.get(resume.id, candidate_id=owner)
            ).text == _CV_TEXT
    finally:
        await engine.dispose()
