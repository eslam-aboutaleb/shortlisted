"""Candidate status writes preserve listing data and enforce owned prior state."""

from dataclasses import replace

import pytest
from tests.unit.infrastructure.test_in_memory_discovery_stores import (
    CANDIDATE,
    NOW,
    OTHER,
    _job,
)

from app.domain.common.text_norm import JobStatus
from app.infrastructure.db.mappers.job import job_to_record
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.repositories.in_memory.job import InMemoryJobRepository
from app.infrastructure.db.repositories.in_memory.job_store import InMemoryJobStore

pytestmark = pytest.mark.unit


async def test_owned_status_compare_and_set_and_rediscovery_preserve_each_others_fields():
    session = MemorySession()
    store = InMemoryJobStore(session)
    repository = InMemoryJobRepository(session)
    job = _job()
    await store.save_discovered(candidate_id=CANDIDATE, jobs=[job], discovered_at=NOW)
    await session.commit()
    assert (
        await repository.compare_and_set_status(
            job.id,
            candidate_id=OTHER,
            expected=JobStatus.DISCOVERED,
            status=JobStatus.SHORTLISTED,
        )
        is None
    )
    changed = await repository.compare_and_set_status(
        job.id,
        candidate_id=CANDIDATE,
        expected=JobStatus.DISCOVERED,
        status=JobStatus.SHORTLISTED,
    )
    assert changed is not None and changed.description_text == job.description
    assert (
        await repository.compare_and_set_status(
            job.id,
            candidate_id=CANDIDATE,
            expected=JobStatus.DISCOVERED,
            status=JobStatus.APPLIED,
        )
        is None
    )
    refreshed = await store.save_discovered(
        candidate_id=CANDIDATE,
        jobs=[replace(job, description="Fresh listing")],
        discovered_at=NOW,
    )
    assert refreshed[0].status is JobStatus.SHORTLISTED
    assert (
        refreshed[0].id == job.id and refreshed[0].description_text == "Fresh listing"
    )


async def test_upserting_twice_before_commit_is_one_staged_owned_job():
    session = MemorySession()
    repository = InMemoryJobRepository(session)
    store = InMemoryJobStore(session)
    job = _job()
    await repository.upsert(
        job_to_record(
            job, candidate_id=CANDIDATE, discovered_at=NOW, status=JobStatus.SHORTLISTED
        )
    )
    refreshed = await store.save_discovered(
        candidate_id=CANDIDATE,
        jobs=[replace(job, description="New details")],
        discovered_at=NOW,
    )
    assert session.committed_rows("jobs") == []
    await session.commit()
    assert len(session.committed_rows("jobs")) == 1
    assert refreshed[0].id == job.id and refreshed[0].status is JobStatus.SHORTLISTED
    assert refreshed[0].description_text == "New details"
