"""One owned job read serves all transports without leaking another tenant's analysis."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.application.job.read import read_owned_job
from app.domain.common.errors import BlockedError
from app.domain.common.ids import CandidateId, JobId
from app.domain.ports import JobRecord

pytestmark = pytest.mark.unit


def _uow(owner="alice"):
    record = JobRecord(
        id=JobId("job-1"),
        candidate_id=CandidateId(owner),
        fingerprint="fixture",
        source="fixture",
        external_id="1",
        url="https://employer.example/1",
        title="Engineer",
        company="Fixture",
        company_normalized="fixture",
        discovered_at=datetime.now(UTC),
    )
    uow = AsyncMock()
    uow.__aenter__.return_value = uow
    uow.repositories = SimpleNamespace(
        jobs=SimpleNamespace(get=AsyncMock(return_value=record)),
        job_matches=SimpleNamespace(get=AsyncMock(return_value=None)),
        not_interested=SimpleNamespace(get=AsyncMock(return_value=None)),
    )
    return uow, record


async def test_owned_read_returns_original_record_and_explicit_absent_analysis():
    uow, record = _uow()
    result = await read_owned_job(
        uow=uow, candidate_id=CandidateId("alice"), job_id=record.id
    )
    assert result is not None and result.record == record
    assert result.match is None and result.decision is None
    uow.repositories.jobs.get.assert_awaited_once_with(
        record.id, candidate_id=CandidateId("alice")
    )


async def test_foreign_job_is_refused_before_analysis_is_read():
    uow, record = _uow("bob")
    assert (
        await read_owned_job(
            uow=uow, candidate_id=CandidateId("alice"), job_id=record.id
        )
        is None
    )
    uow.repositories.job_matches.get.assert_not_awaited()
    uow.repositories.not_interested.get.assert_not_awaited()


async def test_missing_and_unowned_job_have_the_same_result():
    uow, _ = _uow()
    uow.repositories.jobs.get.return_value = None
    assert (
        await read_owned_job(
            uow=uow, candidate_id=CandidateId("alice"), job_id=JobId("missing")
        )
        is None
    )
    uow.repositories.job_matches.get.assert_not_awaited()


async def test_mismatched_analysis_fails_closed():
    uow, record = _uow()
    uow.repositories.job_matches.get.return_value = SimpleNamespace(
        candidate_id="bob", job_id=record.id
    )
    with pytest.raises(BlockedError):
        await read_owned_job(
            uow=uow, candidate_id=CandidateId("alice"), job_id=record.id
        )
