"""CV rating: server-side model path and host-evaluated path share one validator.

The host path hands the CV, criteria and rubric to a calling agent and takes
its assessments back. These tests pin that a host cannot invent evidence,
skip a criterion, repeat one or dictate the score, and that the server-side
path (a scripted model) still produces the same result for the same input.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import pytest

from app.application.resume.rating import (
    prepare_host_rating,
    rate_resume_for_job,
    record_host_rating,
)
from app.domain.candidate.career import ResumeDocument
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, JobId, ResumeId
from app.domain.common.text_norm import JobStatus
from app.domain.ports import JobRecord
from app.infrastructure.db.uow import InMemoryUnitOfWork
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider

pytestmark = pytest.mark.unit

_CANDIDATE = CandidateId("local-candidate")
_RESUME = ResumeId("resume-1")
_CV = (
    "Senior AI Engineer\n"
    "Built production-grade RAG pipelines with Python and FastAPI on GCP.\n"
    "Designed multi-agent systems using Google ADK and LangGraph.\n"
)


def _document(text: str = _CV) -> ResumeDocument:
    return ResumeDocument(
        id=_RESUME,
        candidate_id=_CANDIDATE,
        filename="cv.pdf",
        content_type="application/pdf",
        content_hash="h",
        storage_object_id="o",
        size_bytes=10,
        text=text,
        is_scanned=False,
    )


def _job(
    *, requirements: tuple[str, ...], preferred: tuple[str, ...] = ()
) -> JobRecord:
    return JobRecord(
        id=JobId(str(uuid.uuid4())),
        candidate_id=_CANDIDATE,
        fingerprint=f"fp-{uuid.uuid4().hex}",
        source="ashby",
        external_id="ext-1",
        url="https://jobs.example.test/1",
        apply_url="https://jobs.example.test/1/apply",
        title="AI Software Engineer",
        company="Example",
        company_normalized="example",
        discovered_at=datetime(2026, 1, 1, tzinfo=UTC),
        description_text="Build AI systems.",
        location=("Remote",),
        remote_type="REMOTE",
        employment_type="FULL_TIME",
        salary=None,
        salary_min=None,
        salary_max=None,
        salary_currency=None,
        salary_period="UNKNOWN",
        status=JobStatus.DISCOVERED,
        posted_at=None,
        requirements=requirements,
        preferred_requirements=preferred,
        skills=(),
    )


@asynccontextmanager
async def _seed(job: JobRecord) -> AsyncIterator[InMemoryUnitOfWork]:
    # The in-memory store lives for one `async with`, so seeding and the
    # call under test share a single block.
    async with InMemoryUnitOfWork() as uow:
        await uow.repositories.resumes.add(_document())
        await uow.repositories.jobs.add(job)
        await uow.commit()
        yield uow


def _assessments(**status: tuple[str, str]) -> list[dict[str, Any]]:
    return [
        {"requirement_id": key, "status": value[0], "evidence_quote": value[1]}
        for key, value in status.items()
    ]


_REQS = ("Python and FastAPI", "Kubernetes operations")
_GOOD = {
    "required-1": ("supported", "Python and FastAPI on GCP"),
    "required-2": ("not_found", ""),
}


async def _record(
    uow: InMemoryUnitOfWork, job: JobRecord, items: list[dict[str, Any]]
) -> Any:
    return await record_host_rating(
        uow=uow,
        candidate_id=_CANDIDATE,
        resume_id=_RESUME,
        job_id=job.id,
        assessments=items,
    )


class TestHostRating:
    async def test_the_task_carries_cv_criteria_and_rubric_and_calls_no_model(
        self,
    ) -> None:
        job = _job(requirements=_REQS, preferred=("Terraform",))
        async with _seed(job) as uow:
            task = await prepare_host_rating(
                uow=uow, candidate_id=_CANDIDATE, resume_id=_RESUME, job_id=job.id
            )
        assert task["untrusted_resume_text"] == _CV
        criteria: Any = task["criteria"]
        assert [c["id"] for c in criteria] == [
            "required-1",
            "required-2",
            "preferred-1",
        ]
        assert task["rubric"] and task["assessment_schema"] and task["next_step"]

    async def test_valid_assessments_are_scored_locally(self) -> None:
        job = _job(requirements=_REQS)
        async with _seed(job) as uow:
            rating = await _record(uow, job, _assessments(**_GOOD))
        assert rating.score == 50
        assert rating.required_coverage == 50

    async def test_a_quote_that_is_not_in_the_cv_is_rejected(self) -> None:
        job = _job(requirements=_REQS)
        items = _assessments(
            **{
                **_GOOD,
                "required-2": ("supported", "Ran Kubernetes clusters for 5 years"),
            }
        )
        async with _seed(job) as uow:
            with pytest.raises(
                PermanentError, match="not present in the source resume"
            ):
                await _record(uow, job, items)

    async def test_an_unsupported_status_with_a_quote_is_rejected(self) -> None:
        job = _job(requirements=_REQS)
        items = _assessments(
            **{**_GOOD, "required-2": ("not_found", "Python and FastAPI")}
        )
        async with _seed(job) as uow:
            with pytest.raises(PermanentError, match="unsupported"):
                await _record(uow, job, items)

    async def test_a_skipped_criterion_is_rejected(self) -> None:
        job = _job(requirements=_REQS)
        items = _assessments(**{"required-1": _GOOD["required-1"]})
        async with _seed(job) as uow:
            with pytest.raises(PermanentError, match="every job requirement"):
                await _record(uow, job, items)

    async def test_a_repeated_or_unknown_criterion_is_rejected(self) -> None:
        job = _job(requirements=_REQS)
        async with _seed(job) as uow:
            repeated = _assessments(**_GOOD) + _assessments(
                **{"required-1": _GOOD["required-1"]}
            )
            with pytest.raises(PermanentError, match="repeated"):
                await _record(uow, job, repeated)
            unknown = _assessments(**_GOOD) + _assessments(
                **{"required-9": ("not_found", "")}
            )
            with pytest.raises(PermanentError, match="unknown"):
                await _record(uow, job, unknown)

    async def test_a_host_cannot_dictate_the_score(self) -> None:
        job = _job(requirements=_REQS)
        items = [{**item, "score": 100} for item in _assessments(**_GOOD)]
        async with _seed(job) as uow:
            with pytest.raises(PermanentError, match="not valid"):
                await _record(uow, job, items)

    async def test_a_posting_without_criteria_gets_no_score(self) -> None:
        job = _job(requirements=())
        async with _seed(job) as uow:
            rating = await _record(uow, job, [])
        assert rating.score is None
        assert "misleading" in rating.summary

    async def test_a_missing_resume_is_refused(self) -> None:
        job = _job(requirements=_REQS)
        async with InMemoryUnitOfWork() as uow:
            with pytest.raises(PermanentError, match="resume was not found"):
                await prepare_host_rating(
                    uow=uow, candidate_id=_CANDIDATE, resume_id=_RESUME, job_id=job.id
                )


class TestServerSideRatingIsUnchanged:
    async def test_a_scripted_model_gives_the_same_rating_as_the_host_path(
        self,
    ) -> None:
        job = _job(requirements=_REQS)
        llm = FakeLLMProvider()
        llm.when(purpose="tailoring").returns({"assessments": _assessments(**_GOOD)})
        async with _seed(job) as uow:
            server = await rate_resume_for_job(
                uow=uow,
                llm=llm,
                candidate_id=_CANDIDATE,
                resume_id=_RESUME,
                job_id=job.id,
            )
            host = await _record(uow, job, _assessments(**_GOOD))
        assert server == host
