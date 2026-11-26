"""Host-evaluated rating through the real dispatcher, handlers and database.

No model is configured anywhere in this test: the calling agent judges, the
server validates against the stored CV and computes the score.
"""

from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest
from tests.integration.test_jobs_api import _job
from tests.unit.application.resume.test_tailoring import _document

from app.application.capabilities.external import ExternalDispatcher
from app.domain.common.ids import CandidateId, ResumeId
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.routers.mcp_facade import _rating_handlers, get_uow

pytestmark = pytest.mark.integration


async def test_a_host_agent_rates_a_cv_with_no_model_and_cannot_invent_evidence(
    settings,
):
    engine = build_engine(settings)
    owner = CandidateId(str(uuid4()))
    resume = replace(_document(), id=ResumeId(str(uuid4())), candidate_id=owner)
    job = replace(
        _job(owner, 1, title="Python Engineer"),
        requirements=("Python", "Kubernetes"),
        preferred_requirements=(),
        skills=(),
    )

    def factory():
        return SqlAlchemyUnitOfWork(engine=engine)

    request = SimpleNamespace(
        app=SimpleNamespace(dependency_overrides={}, state=SimpleNamespace()),
    )
    request.app.dependency_overrides[get_uow] = factory
    principal = SimpleNamespace(candidate_id=owner)
    dispatcher = ExternalDispatcher(
        granted_scopes=lambda: ["resumes:evaluate"],
        handlers=_rating_handlers(request=request, principal=principal),  # type: ignore[arg-type]
    )
    try:
        async with factory() as uow:
            await uow.repositories.resumes.add(resume)
            await uow.repositories.jobs.upsert(job)
            await uow.commit()
        args = {"resume_id": str(resume.id), "job_id": str(job.id)}

        task = await dispatcher.call("get_rating_task", args)
        assert task["status"] == "succeeded", task
        assert [c["id"] for c in task["data"]["criteria"]] == [
            "required-1",
            "required-2",
        ]
        assert "Python" in task["data"]["untrusted_resume_text"]

        invented = await dispatcher.call(
            "submit_rating",
            {
                **args,
                "assessments": [
                    {
                        "requirement_id": "required-1",
                        "status": "supported",
                        "evidence_quote": "Python",
                    },
                    {
                        "requirement_id": "required-2",
                        "status": "supported",
                        "evidence_quote": "Ran Kubernetes clusters",
                    },
                ],
            },
        )
        assert invented["status"] == "failed"
        assert invented["error"]["code"] == "invalid_arguments"

        honest = await dispatcher.call(
            "submit_rating",
            {
                **args,
                "assessments": [
                    {
                        "requirement_id": "required-1",
                        "status": "supported",
                        "evidence_quote": "Python",
                    },
                    {
                        "requirement_id": "required-2",
                        "status": "not_found",
                        "evidence_quote": "",
                    },
                ],
            },
        )
        assert honest["status"] == "succeeded", honest
        assert honest["data"]["rating"]["score"] == 50
        assert honest["data"]["evaluated_by"] == "host_agent"

        stranger = SimpleNamespace(candidate_id=CandidateId(str(uuid4())))
        foreign = ExternalDispatcher(
            granted_scopes=lambda: ["resumes:evaluate"],
            handlers=_rating_handlers(request=request, principal=stranger),  # type: ignore[arg-type]
        )
        denied = await foreign.call("get_rating_task", args)
        assert denied["status"] == "failed"
        assert denied["error"]["code"] == "not_found"
        assert "Python" not in str(denied)
    finally:
        await engine.dispose()


async def test_screen_jobs_runs_through_the_dispatcher_without_returning_the_cv(
    settings,
):
    engine = build_engine(settings)
    owner = CandidateId(str(uuid4()))
    resume = replace(_document(), id=ResumeId(str(uuid4())), candidate_id=owner)
    fits = replace(
        _job(owner, 1, title="Python Engineer"),
        skills=("python", "fastapi"),
        requirements=(),
    )
    misses = replace(
        _job(owner, 2, title="Dotnet Engineer"),
        skills=(".net", "c#", "azure"),
        requirements=(),
    )

    def factory():
        return SqlAlchemyUnitOfWork(engine=engine)

    request = SimpleNamespace(
        app=SimpleNamespace(
            dependency_overrides={get_uow: factory}, state=SimpleNamespace()
        )
    )
    dispatcher = ExternalDispatcher(
        granted_scopes=lambda: ["resumes:evaluate"],
        handlers=_rating_handlers(
            request=request,  # type: ignore[arg-type]
            principal=SimpleNamespace(candidate_id=owner),
        ),
    )
    try:
        async with factory() as uow:
            await uow.repositories.resumes.add(resume)
            await uow.repositories.jobs.upsert(fits)
            await uow.repositories.jobs.upsert(misses)
            await uow.commit()
        out = await dispatcher.call(
            "screen_jobs",
            {"resume_id": str(resume.id), "job_ids": [str(misses.id), str(fits.id)]},
        )
        assert out["status"] == "succeeded", out
        assert out["data"]["survivors"] == [str(fits.id)]
        assert [r["decision"] for r in out["data"]["results"]] == ["keep", "drop"]
        assert resume.text not in str(out)
    finally:
        await engine.dispose()
