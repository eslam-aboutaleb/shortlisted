"""Autopilot answers through the real dispatcher, handlers and database.

The questions are the ones on the real Gramian Workable form. No model runs:
the host answers, the server checks.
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

CV = (
    "Master of Business Administration (AI in Business Track) | AAST | 2023 - 2025\n"
    "Backend and ML engineer. Built RAG pipelines in Python for 5 years at Acme."
)
POSTING = "Contract role. Availability of approximately 15 hours per week is expected."

QUESTIONS = [
    {
        "id": "degree",
        "label": "What is your highest completed academic qualification in a relevant "
        "quantitative discipline?",
        "kind": "radio",
        "options": [
            "Master's degree",
            "PhD",
            "Other doctoral or equivalent research qualification",
        ],
    },
    {
        "id": "hours",
        "label": "Can you commit approximately 15 hours per week?",
        "kind": "radio",
        "options": ["YES", "NO"],
    },
    {"id": "rate", "label": "What is your expected hourly rate?", "kind": "text"},
    {
        "id": "gender",
        "label": "What is your gender? (voluntary self-identification)",
        "kind": "select",
        "options": ["Male", "Female", "Decline to say"],
    },
]


async def test_a_host_agent_answers_a_form_and_cannot_invent_cv_evidence(settings):
    engine = build_engine(settings)
    owner = CandidateId(str(uuid4()))
    resume = replace(_document(CV), id=ResumeId(str(uuid4())), candidate_id=owner)
    job = replace(_job(owner, 1, title="ML Engineer"), description_text=POSTING)

    def factory():
        return SqlAlchemyUnitOfWork(engine=engine)

    request = SimpleNamespace(
        app=SimpleNamespace(
            dependency_overrides={get_uow: factory}, state=SimpleNamespace()
        ),
    )
    dispatcher = ExternalDispatcher(
        granted_scopes=lambda: ["resumes:evaluate"],
        handlers=_rating_handlers(
            request=request, principal=SimpleNamespace(candidate_id=owner)
        ),  # type: ignore[arg-type]
    )
    try:
        async with factory() as uow:
            await uow.repositories.resumes.add(resume)
            await uow.repositories.jobs.upsert(job)
            await uow.commit()
        base = {
            "resume_id": str(resume.id),
            "job_id": str(job.id),
            "questions": QUESTIONS,
        }

        task = await dispatcher.call("get_answer_task", base)
        assert task["status"] == "succeeded", task
        by_id = {q["id"]: q for q in task["data"]["questions"]}
        assert by_id["degree"]["answer_format"] == "exactly one of options"
        assert by_id["gender"]["user_decision_only"] is True
        assert by_id["rate"]["user_decision_only"] is False
        assert "Master of Business" in task["data"]["untrusted_resume_text"]

        def answers(**overrides):
            items = {
                "degree": {
                    "question_id": "degree",
                    "answer": "Master's degree",
                    "basis": "profile",
                    "evidence_quote": "Master of Business Administration",
                },
                "hours": {
                    "question_id": "hours",
                    "answer": "yes",
                    "basis": "job_posting",
                    "evidence_quote": "approximately 15 hours per week",
                },
                "rate": {
                    "question_id": "rate",
                    "answer": "20 USD",
                    "basis": "market",
                    "note": "Remote ML contract rates for Egypt vs US: https://example.test/rates",
                },
                "gender": {"question_id": "gender", "answer": "", "basis": "unknown"},
            }
            items.update(overrides)
            return list(items.values())

        invented = await dispatcher.call(
            "submit_answers",
            {
                **base,
                "answers": answers(
                    degree={
                        "question_id": "degree",
                        "answer": "PhD",
                        "basis": "profile",
                        "evidence_quote": "PhD in Machine Learning from MIT",
                    }
                ),
            },
        )
        assert invented["status"] == "failed"
        assert "not present in the stored CV" in invented["error"]["message"]

        off_menu = await dispatcher.call(
            "submit_answers",
            {
                **base,
                "answers": answers(
                    hours={
                        "question_id": "hours",
                        "answer": "Maybe",
                        "basis": "job_posting",
                        "evidence_quote": "approximately 15 hours per week",
                    }
                ),
            },
        )
        assert off_menu["status"] == "failed"
        assert "not one of the question's options" in off_menu["error"]["message"]

        ok = await dispatcher.call("submit_answers", {**base, "answers": answers()})
        assert ok["status"] == "succeeded", ok
        data = ok["data"]
        assert data["ready_for_form"] == {"degree": "Master's degree"}
        assert data["proposed_for_user_review"] == {"hours": "YES", "rate": "20 USD"}
        assert {f["question_id"] for f in data["flags"]} == {"hours", "rate"}
        assert [n["question_id"] for n in data["needs_user"]] == ["gender"]
        assert data["complete"] is False
        assert data["banked"] == 1  # only the CV-grounded answer
        assert data["submitted"] is False

        stated = await dispatcher.call(
            "submit_answers",
            {
                **base,
                "questions": [
                    {
                        "id": "years",
                        "label": "How many years of AI/ML experience do you have?",
                        "kind": "text",
                    }
                ],
                "answers": [
                    {
                        "question_id": "years",
                        "answer": "6",
                        "basis": "user_stated",
                        "note": "User said: 6 years of AI/ML experience in total",
                    }
                ],
            },
        )
        assert stated["status"] == "succeeded", stated
        assert stated["data"]["ready_for_form"] == {"years": "6"}
        again = await dispatcher.call("get_answer_task", base)
        assert any(
            "6 years of AI/ML" in f for f in again["data"]["untrusted_profile_facts"]
        )

        stranger = SimpleNamespace(candidate_id=CandidateId(str(uuid4())))
        foreign = ExternalDispatcher(
            granted_scopes=lambda: ["resumes:evaluate"],
            handlers=_rating_handlers(request=request, principal=stranger),  # type: ignore[arg-type]
        )
        denied = await foreign.call("get_answer_task", base)
        assert denied["status"] == "failed"
        assert "Master of Business" not in str(denied)
    finally:
        await engine.dispose()
