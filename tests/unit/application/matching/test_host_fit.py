"""Host-judged fit: the calling agent judges, the server validates and stores.

Recommended jobs used to need a model key: with none, discovery found
thousands of postings and the dashboard recommended none of them. These tests
pin the model-free path: a batch of the candidate's unjudged postings goes out
with their own stated terms, verdicts come back, and what is stored is a host
judgement marked as one - never a score nobody made.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import pytest

from app.application.matching.host_fit import (
    HOST_MODEL_VERSION,
    prepare_fit_review,
    record_fit_review,
)
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, JobId
from app.domain.common.text_norm import JobStatus, Seniority
from app.domain.job_search.preferences import SearchPreferences
from app.domain.matching.ports import JobMatchRecord
from app.domain.ports import JobRecord
from app.infrastructure.db.uow import InMemoryUnitOfWork

pytestmark = pytest.mark.unit

_CANDIDATE = CandidateId("local-candidate")
_OTHER_CANDIDATE = CandidateId("other-candidate")

_PREFERENCES = SearchPreferences(
    included_roles=("AI Engineer", "Machine Learning Engineer"),
    technologies=("Python", "LangGraph"),
    locations=("Cairo", "Remote"),
    seniority_levels=(Seniority.MID,),
)


def _job(
    *,
    title: str = "AI Software Engineer",
    status: JobStatus = JobStatus.DISCOVERED,
    candidate_id: CandidateId = _CANDIDATE,
) -> JobRecord:
    return JobRecord(
        id=JobId(str(uuid.uuid4())),
        candidate_id=candidate_id,
        fingerprint=f"fp-{uuid.uuid4().hex}",
        source="ashby",
        external_id=f"ext-{uuid.uuid4().hex[:8]}",
        url="https://jobs.example.test/1",
        apply_url="https://jobs.example.test/1/apply",
        title=title,
        company="Example",
        company_normalized="example",
        discovered_at=datetime(2026, 1, 1, tzinfo=UTC),
        description_text="Build retrieval pipelines with Python and LangGraph.",
        location=("Remote",),
        remote_type="REMOTE",
        employment_type="FULL_TIME",
        salary=None,
        salary_min=None,
        salary_max=None,
        salary_currency=None,
        salary_period="UNKNOWN",
        status=status,
        posted_at=None,
        requirements=("Python",),
        preferred_requirements=(),
        skills=(),
    )


@asynccontextmanager
async def _seed(*jobs: JobRecord) -> AsyncIterator[InMemoryUnitOfWork]:
    async with InMemoryUnitOfWork() as uow:
        for job in jobs:
            await uow.repositories.jobs.add(job)
        await uow.commit()
        yield uow


async def _prepare(uow: InMemoryUnitOfWork, *, limit: int = 20) -> dict[str, Any]:
    return await prepare_fit_review(
        uow=uow,
        candidate_id=_CANDIDATE,
        preferences=_PREFERENCES,
        limit=limit,
    )


async def _record(uow: InMemoryUnitOfWork, verdicts: list[dict[str, Any]]) -> dict[str, Any]:
    return await record_fit_review(uow=uow, candidate_id=_CANDIDATE, verdicts=verdicts)


class TestPrepareFitReview:
    async def test_the_batch_carries_the_candidates_own_terms(self) -> None:
        job = _job()
        async with _seed(job) as uow:
            task = await _prepare(uow)
        assert task["candidate"]["roles"] == ["AI Engineer", "Machine Learning Engineer"]
        assert task["candidate"]["technologies"] == ["Python", "LangGraph"]
        assert task["candidate"]["locations"] == ["Cairo", "Remote"]
        assert [posting["job_id"] for posting in task["postings"]] == [str(job.id)]
        assert task["postings"][0]["untrusted_posting_text"].startswith("Build retrieval")
        assert task["rules"] and task["next_step"].startswith("Call submit_fit")

    async def test_the_batch_respects_the_limit(self) -> None:
        jobs = [_job() for _ in range(3)]
        async with _seed(*jobs) as uow:
            task = await _prepare(uow, limit=2)
        assert len(task["postings"]) == 2

    async def test_a_posting_already_judged_is_not_sent_again(self) -> None:
        judged, fresh = _job(), _job()
        async with _seed(judged, fresh) as uow:
            await uow.repositories.job_matches.upsert(
                JobMatchRecord(
                    candidate_id=_CANDIDATE,
                    job_id=judged.id,
                    score=70,
                    weighted_score=70.0,
                    components={},
                    model_version="model-v1",
                )
            )
            await uow.commit()
            task = await _prepare(uow)
        assert [posting["job_id"] for posting in task["postings"]] == [str(fresh.id)]

    async def test_a_posting_the_candidate_acted_on_is_not_offered(self) -> None:
        async with _seed(_job(status=JobStatus.SHORTLISTED)) as uow:
            task = await _prepare(uow)
        assert task["postings"] == []

    async def test_no_model_runs_and_no_score_is_invented(self) -> None:
        async with _seed(_job()) as uow:
            task = await _prepare(uow)
        assert "score" not in task["postings"][0]
        assert "fit_score" not in task


class TestRecordFitReview:
    async def test_a_verdict_is_stored_as_a_host_judgement(self) -> None:
        job = _job()
        async with _seed(job) as uow:
            result = await _record(
                uow,
                [
                    {
                        "job_id": str(job.id),
                        "score": 78,
                        "strengths": ["Python pipelines"],
                        "gaps": ["No Kubernetes"],
                        "note": "Close to the stated role.",
                    }
                ],
            )
            # The caller owns the transaction, so the row is committed here the
            # way the endpoint commits it before reading the stored match.
            await uow.commit()
            stored = await uow.repositories.job_matches.get(job_id=job.id)
            assert result["recorded"] == 1
        assert result["evaluated_by"] == HOST_MODEL_VERSION
        assert stored is not None
        assert stored.score == 78
        # The ranking orders by `weighted_score`; a host verdict is one
        # judgement, so it is the score itself and never a number derived
        # from it.
        assert stored.weighted_score == 78.0
        assert stored.model_version == HOST_MODEL_VERSION
        assert stored.components["evaluated_by"] == "host_agent"
        assert stored.strengths == ("Python pipelines",)

    async def test_a_score_outside_zero_to_hundred_is_refused(self) -> None:
        job = _job()
        async with _seed(job) as uow:
            with pytest.raises(PermanentError, match="whole number from 0 to 100"):
                await _record(uow, [{"job_id": str(job.id), "score": 140}])

    async def test_a_boolean_score_is_not_a_score(self) -> None:
        job = _job()
        async with _seed(job) as uow:
            with pytest.raises(PermanentError, match="whole number from 0 to 100"):
                await _record(uow, [{"job_id": str(job.id), "score": True}])

    async def test_a_posting_that_is_not_the_candidates_is_refused(self) -> None:
        job = _job(candidate_id=_OTHER_CANDIDATE)
        async with _seed(job) as uow:
            with pytest.raises(PermanentError, match="no such posting for this candidate"):
                await _record(uow, [{"job_id": str(job.id), "score": 50}])

    async def test_a_posting_already_acted_on_is_refused(self) -> None:
        job = _job(status=JobStatus.APPLIED)
        async with _seed(job) as uow:
            with pytest.raises(PermanentError, match="already been acted on"):
                await _record(uow, [{"job_id": str(job.id), "score": 50}])

    async def test_an_overlong_strength_is_refused_rather_than_truncated(self) -> None:
        job = _job()
        async with _seed(job) as uow:
            with pytest.raises(PermanentError, match="200 characters or fewer"):
                await _record(
                    uow,
                    [{"job_id": str(job.id), "score": 50, "strengths": ["x" * 201]}],
                )

    async def test_an_empty_review_is_refused(self) -> None:
        async with _seed(_job()) as uow:
            with pytest.raises(PermanentError, match="at least one verdict"):
                await _record(uow, [])
