# ruff: noqa: RUF001
"""Host answers from server-derived CV facts: degrees, durations, tools."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, ClassVar

import pytest

from app.application.answers.host_answers import prepare_answer_task, record_answers
from app.domain.candidate.career import ResumeDocument
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, JobId, ResumeId
from app.domain.common.text_norm import JobStatus
from app.domain.ports import JobRecord
from app.infrastructure.db.uow import InMemoryUnitOfWork

pytestmark = pytest.mark.unit

_CANDIDATE = CandidateId("local-candidate")
_RESUME = ResumeId("resume-1")
_CV = """Eslam Ehab Aboutaleb
Senior AI Fullstack / GenAI Engineer
Professional Experience
Senior AI / Fullstack Engineer | VALEO AI4ALL Mar 2025 – Present
Designed multi-agent AI systems using Google ADK and LangGraph.
Software Application Engineer | VALEO VCORE Aug 2021 – Mar 2025
Engineered Python and Groovy automation tools.
Software Test Engineer | Singleclic Nov 2020 – Aug 2021
Designed automation frameworks using Selenium.
Technical Skills
AI Agents & Orchestration: Google ADK, LangGraph, LangChain, A2A Protocol, MCP, LiteLLM
Education
Master of Business Administration (AI in Business Track) | AAST | 2023 – 2025
B.Sc. Mechatronics Engineering | October 6 University | 2015 – 2019
"""


def _document() -> ResumeDocument:
    return ResumeDocument(
        id=_RESUME,
        candidate_id=_CANDIDATE,
        filename="cv.pdf",
        content_type="application/pdf",
        content_hash="h",
        storage_object_id="o",
        size_bytes=10,
        text=_CV,
        is_scanned=False,
    )


def _job() -> JobRecord:
    return JobRecord(
        id=JobId(str(uuid.uuid4())),
        candidate_id=_CANDIDATE,
        fingerprint=f"fp-{uuid.uuid4().hex}",
        source="workable",
        external_id="ext-1",
        url="https://jobs.example.test/1",
        apply_url="https://jobs.example.test/1/apply",
        title="Machine Learning Research & Engineering Specialist",
        company="Gramian Consulting Group",
        company_normalized="gramian",
        discovered_at=datetime(2026, 1, 1, tzinfo=UTC),
        description_text="Train and fine-tune LLMs for autonomous agents.",
        location=("Remote",),
        remote_type="REMOTE",
        employment_type="CONTRACT",
        salary=None,
        salary_min=None,
        salary_max=None,
        salary_currency=None,
        salary_period="UNKNOWN",
        status=JobStatus.DISCOVERED,
        posted_at=None,
        requirements=("LLM training",),
        preferred_requirements=(),
        skills=(),
    )


@asynccontextmanager
async def _seed(job: JobRecord) -> AsyncIterator[InMemoryUnitOfWork]:
    async with InMemoryUnitOfWork() as uow:
        await uow.repositories.resumes.add(_document())
        await uow.repositories.jobs.add(job)
        await uow.commit()
        yield uow


_QUAL = {
    "id": "qualification",
    "label": "What is your highest qualification in a relevant discipline?",
    "kind": "radio",
    "options": ["Master's degree", "PhD", "Other"],
}
_YEARS = {
    "id": "ml_years",
    "label": "How many years of hands-on AI/ML experience do you have?",
    "kind": "radio",
    "options": ["1-2", "3-4", "5-7", "8+"],
}
_AGENTS = {
    "id": "coding_agents",
    "label": "Do you use coding agents in your Python work?",
    "kind": "radio",
    "options": ["Yes", "No"],
}
_HOURS = {
    "id": "hours",
    "label": "Can you commit 15 hours per week?",
    "kind": "radio",
    "options": ["Yes", "No"],
}
_GDPR = {
    "id": "gdpr",
    "label": "I consent to my data being processed under GDPR.",
    "kind": "radio",
    "options": ["Yes", "No"],
}
_QUESTIONS = [_QUAL, _YEARS, _AGENTS, _HOURS, _GDPR]

_DEGREE_QUOTE = "Master of Business Administration (AI in Business Track) | AAST | 2023 – 2025"
_AI_ROLE_QUOTE = "Senior AI / Fullstack Engineer | VALEO AI4ALL Mar 2025 – Present"
_TOOLS_QUOTE = (
    "AI Agents & Orchestration: Google ADK, LangGraph, LangChain, A2A Protocol, MCP, LiteLLM"
)


class TestPrepareDerivedFacts:
    async def test_derived_facts_ship_with_the_task(self) -> None:
        job = _job()
        async with _seed(job) as uow:
            task = await prepare_answer_task(
                uow=uow,
                candidate_id=_CANDIDATE,
                resume_id=_RESUME,
                job_id=job.id,
                questions=list(_QUESTIONS),
            )
        keys = {f["key"] for f in task["derived_facts"]}
        assert {"experience.total", "experience.ai_ml", "education.highest"} <= keys
        assert "derived" in task["bases"]
        assert any("plain words" in rule for rule in task["rules"])


class TestRecordDerived:
    async def _record(self, answers: list[dict[str, Any]]) -> dict[str, Any]:
        job = _job()
        async with _seed(job) as uow:
            return await record_answers(
                uow=uow,
                candidate_id=_CANDIDATE,
                resume_id=_RESUME,
                job_id=job.id,
                questions=list(_QUESTIONS),
                answers=answers,
            )

    def _derived_answers(self) -> list[dict[str, Any]]:
        return [
            {
                "question_id": "qualification",
                "basis": "derived",
                "derived_key": "education.highest",
                "answer": "Master's degree",
                "evidence_quote": _DEGREE_QUOTE,
            },
            {
                "question_id": "ml_years",
                "basis": "derived",
                "derived_key": "experience.ai_ml",
                "answer": "1-2",
                "evidence_quote": _AI_ROLE_QUOTE,
            },
            {
                "question_id": "coding_agents",
                "basis": "derived",
                "derived_key": "tools.agentic_frameworks",
                "answer": "Yes",
                "evidence_quote": _TOOLS_QUOTE,
            },
            {"question_id": "hours", "basis": "unknown", "answer": ""},
            {"question_id": "gdpr", "basis": "unknown", "answer": ""},
        ]

    async def test_degree_goes_ready_durations_and_tools_are_proposed(self) -> None:
        result = await self._record(self._derived_answers())
        assert result["ready_for_form"] == {
            "qualification": "Master's degree",
            "coding_agents": "Yes",
        }
        assert result["proposed_for_user_review"] == {"ml_years": "1-2"}
        assert {n["question_id"] for n in result["needs_user"]} == {"hours", "gdpr"}

    async def test_wrong_bucket_is_rejected(self) -> None:
        answers = self._derived_answers()
        answers[1]["answer"] = "5-7"
        with pytest.raises(PermanentError, match="bucket"):
            await self._record(answers)

    async def test_quote_outside_the_fact_is_rejected(self) -> None:
        answers = self._derived_answers()
        answers[0]["evidence_quote"] = _AI_ROLE_QUOTE
        with pytest.raises(PermanentError, match="verbatim CV quotes"):
            await self._record(answers)

    async def test_unknown_derived_key_is_rejected(self) -> None:
        answers = self._derived_answers()
        answers[0]["derived_key"] = "education.phd"
        with pytest.raises(PermanentError, match="unknown derived fact key"):
            await self._record(answers)

    async def test_total_duration_answers_a_general_experience_question(self) -> None:
        job = _job()
        questions = [
            {
                "id": "exp",
                "label": "How many years of professional experience do you have?",
                "kind": "text",
            }
        ]
        answers = [
            {
                "question_id": "exp",
                "basis": "derived",
                "derived_key": "experience.total",
                "answer": "6",
                "evidence_quote": _AI_ROLE_QUOTE,
            }
        ]
        async with _seed(job) as uow:
            result = await record_answers(
                uow=uow,
                candidate_id=_CANDIDATE,
                resume_id=_RESUME,
                job_id=job.id,
                questions=questions,
                answers=answers,
            )
        assert result["ready_for_form"] == {"exp": "6"}


class TestHumanVoice:
    async def test_quotation_marks_in_the_answer_are_rejected(self) -> None:
        job = _job()
        questions = [
            {"id": "summary", "label": "Tell us about yourself", "kind": "textarea"},
        ]
        answers = [
            {
                "question_id": "summary",
                "basis": "profile",
                "answer": 'As my CV says, "I build agents"',
                "evidence_quote": "Designed multi-agent AI systems using Google ADK and LangGraph.",
            }
        ]
        async with _seed(job) as uow:
            with pytest.raises(PermanentError, match="plain words"):
                await record_answers(
                    uow=uow,
                    candidate_id=_CANDIDATE,
                    resume_id=_RESUME,
                    job_id=job.id,
                    questions=questions,
                    answers=answers,
                )


class TestInferred:
    async def _one(self, label: str, answer: str, note: str, kind: str = "text") -> dict[str, Any]:
        job = _job()
        questions = [{"id": "q", "label": label, "kind": kind}]
        answers = [{"question_id": "q", "basis": "inferred", "answer": answer, "note": note}]
        async with _seed(job) as uow:
            return await record_answers(
                uow=uow,
                candidate_id=_CANDIDATE,
                resume_id=_RESUME,
                job_id=job.id,
                questions=questions,
                answers=answers,
            )

    async def test_adjacent_skill_goes_to_the_form(self) -> None:
        result = await self._one(
            "Describe your Kubernetes experience",
            "I have worked with Docker and cloud deployments and am comfortable with the basics.",
            "CV shows Docker, Cloud Run and Terraform deployments",
            kind="textarea",
        )
        assert result["ready_for_form"]["q"].startswith("I have worked with Docker")
        assert result["needs_user"] == []

    async def test_motivation_text_goes_to_the_form(self) -> None:
        result = await self._one(
            "Why do you want to work with us?",
            "I build agent systems for a living and this role is exactly that work.",
            "CV: multi-agent systems with Google ADK and LangGraph",
            kind="textarea",
        )
        assert "q" in result["ready_for_form"]

    @pytest.mark.parametrize(
        "label",
        [
            "What was your GPA?",
            "Graduation year",
            "How many years of Kubernetes experience do you have?",
            "List your certifications",
            "Who is your current employer?",
        ],
    )
    async def test_checkable_facts_are_never_inferred(self, label: str) -> None:
        result = await self._one(label, "3", "CV shows related work")
        assert result["ready_for_form"] == {}
        assert [n["question_id"] for n in result["needs_user"]] == ["q"]

    async def test_inferred_needs_a_note(self) -> None:
        with pytest.raises(PermanentError, match="CV evidence"):
            await self._one("Are you comfortable with Docker?", "Yes", "")


class TestGraduationYearAndOptional:
    async def _run(self, questions: list[dict[str, Any]], answers: list[dict[str, Any]]) -> Any:
        job = _job()
        async with _seed(job) as uow:
            return await record_answers(
                uow=uow,
                candidate_id=_CANDIDATE,
                resume_id=_RESUME,
                job_id=job.id,
                questions=questions,
                answers=answers,
            )

    async def test_graduation_year_comes_from_the_cv(self) -> None:
        job = _job()
        async with _seed(job) as uow:
            task = await prepare_answer_task(
                uow=uow,
                candidate_id=_CANDIDATE,
                resume_id=_RESUME,
                job_id=job.id,
                questions=[{"id": "gy", "label": "Graduation year", "kind": "text"}],
            )
        by_key = {f["key"]: f for f in task["derived_facts"]}
        assert by_key["education.graduation_year"]["value"] == "2025"
        assert by_key["education.graduation_year.bachelor"]["value"] == "2019"
        result = await self._run(
            [{"id": "gy", "label": "Graduation year", "kind": "text"}],
            [
                {
                    "question_id": "gy",
                    "basis": "derived",
                    "derived_key": "education.graduation_year",
                    "answer": "2025",
                    "evidence_quote": _DEGREE_QUOTE,
                }
            ],
        )
        assert result["ready_for_form"] == {"gy": "2025"}
        assert result["needs_user"] == []

    async def test_wrong_graduation_year_is_rejected(self) -> None:
        with pytest.raises(PermanentError, match="graduation year"):
            await self._run(
                [{"id": "gy", "label": "Graduation year", "kind": "text"}],
                [
                    {
                        "question_id": "gy",
                        "basis": "derived",
                        "derived_key": "education.graduation_year",
                        "answer": "2024",
                        "evidence_quote": _DEGREE_QUOTE,
                    }
                ],
            )

    async def test_optional_unknown_is_skipped_not_asked(self) -> None:
        result = await self._run(
            [
                {"id": "opt", "label": "Portfolio website", "kind": "text", "required": False},
                {"id": "req", "label": "Portfolio website 2", "kind": "text"},
            ],
            [
                {"question_id": "opt", "basis": "unknown", "answer": ""},
                {"question_id": "req", "basis": "unknown", "answer": ""},
            ],
        )
        assert result["skipped_optional"] == ["opt"]
        assert [n["question_id"] for n in result["needs_user"]] == ["req"]


class TestRestrictedUserStated:
    async def test_user_stated_ethnicity_goes_to_the_form(self) -> None:
        q = [{"id": "eth", "label": "Ethnicity / race", "kind": "text"}]
        job = _job()
        async with _seed(job) as uow:
            result = await record_answers(
                uow=uow,
                candidate_id=_CANDIDATE,
                resume_id=_RESUME,
                job_id=job.id,
                questions=q,
                answers=[
                    {
                        "question_id": "eth",
                        "basis": "user_stated",
                        "answer": "Arab / Middle Eastern (Egyptian)",
                        "note": "User said so on WhatsApp",
                    }
                ],
            )
        assert result["ready_for_form"] == {"eth": "Arab / Middle Eastern (Egyptian)"}

    async def test_inferred_ethnicity_still_asks_the_user(self) -> None:
        q = [{"id": "eth", "label": "Ethnicity / race", "kind": "text"}]
        job = _job()
        async with _seed(job) as uow:
            result = await record_answers(
                uow=uow,
                candidate_id=_CANDIDATE,
                resume_id=_RESUME,
                job_id=job.id,
                questions=q,
                answers=[
                    {
                        "question_id": "eth",
                        "basis": "inferred",
                        "answer": "Arab",
                        "note": "Egyptian CV",
                    }
                ],
            )
        assert [n["question_id"] for n in result["needs_user"]] == ["eth"]


class TestPendingQuestions:
    _KEY = b"unit-test-signing-key-0123456789"
    _Q: ClassVar[dict[str, Any]] = {
        "id": "tz",
        "label": "Which timezone do you work in?",
        "kind": "text",
    }

    async def _ask(self, uow: Any, job: Any) -> dict[str, Any]:
        out = await record_answers(
            uow=uow,
            candidate_id=_CANDIDATE,
            resume_id=_RESUME,
            job_id=job.id,
            questions=[self._Q],
            answers=[{"question_id": "tz", "basis": "unknown", "answer": ""}],
            signing_key=self._KEY,
        )
        return out["needs_user"][0]

    async def test_answer_after_restart_resumes_with_user_provenance(self) -> None:
        from app.application.answers.host_answers import answer_pending

        job = _job()
        async with _seed(job) as uow:
            pending = await self._ask(uow, job)
            assert pending["resume_token"] and pending["revision"]
            result = await answer_pending(
                uow=uow,
                candidate_id=_CANDIDATE,
                resume_id=_RESUME,
                job_id=job.id,
                items=[
                    {
                        "question": self._Q,
                        "resume_token": pending["resume_token"],
                        "answer": "Cairo time, UTC+2",
                        "note": "He said: Cairo time, UTC+2",
                    }
                ],
                signing_key=self._KEY,
            )
            assert result["ready_for_form"] == {"tz": "Cairo time, UTC+2"}
            assert result["completed_questions"] == ["tz"]

    async def test_stale_or_forged_token_is_refused(self) -> None:
        from app.application.answers.host_answers import answer_pending

        job = _job()
        async with _seed(job) as uow:
            pending = await self._ask(uow, job)
            changed = {**self._Q, "label": "Which timezone do you prefer?"}
            for question, token in (
                (changed, pending["resume_token"]),
                (self._Q, "0" * 64),
            ):
                with pytest.raises(PermanentError, match="stale"):
                    await answer_pending(
                        uow=uow,
                        candidate_id=_CANDIDATE,
                        resume_id=_RESUME,
                        job_id=job.id,
                        items=[
                            {
                                "question": question,
                                "resume_token": token,
                                "answer": "x",
                                "note": "x",
                            }
                        ],
                        signing_key=self._KEY,
                    )
            with pytest.raises(PermanentError, match="stale"):
                await answer_pending(
                    uow=uow,
                    candidate_id=_CANDIDATE,
                    resume_id=_RESUME,
                    job_id=_job().id,
                    items=[
                        {
                            "question": self._Q,
                            "resume_token": pending["resume_token"],
                            "answer": "x",
                            "note": "x",
                        }
                    ],
                    signing_key=self._KEY,
                )
