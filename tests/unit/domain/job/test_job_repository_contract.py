"""Behavioral contract for the Job repository (spec §12, §13).

The same behaviors are exercised against Postgres in
`tests/integration/test_job_repository.py`: a change to one
implementation must be mirrored in the other, so the two
files assert the same properties.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, JobId
from app.domain.common.pagination import Cursor
from app.domain.common.text_norm import JobStatus
from app.domain.ports import JobRecord
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from tests.integration._persistent_uow import PersistentUnitOfWork

pytestmark = pytest.mark.unit

_CANDIDATE = CandidateId("contract-candidate")
_OTHER_CANDIDATE = CandidateId("other-candidate")
_DISCOVERED = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def shared() -> MemorySession:
    """A session shared across the transactions of one test.

    The in-memory UoW builds a fresh session per transaction;
    a repository's durability is only observable across
    transactions over a shared one. Fresh per test, so no
    test sees another test's rows.
    """
    return MemorySession()


def _record(
    *,
    fingerprint: str = "fp-1",
    job_id: str = "job-1",
    source: str = "greenhouse",
    status: JobStatus = JobStatus.DISCOVERED,
    posted_at: datetime | None = None,
    discovered_at: datetime = _DISCOVERED,
    candidate: CandidateId = _CANDIDATE,
    title: str = "Senior Engineer",
) -> JobRecord:
    return JobRecord(
        id=JobId(job_id),
        candidate_id=candidate,
        fingerprint=fingerprint,
        source=source,
        external_id=f"ext-{fingerprint}",
        url=f"https://example.com/jobs/{fingerprint}",
        title=title,
        company="Acme",
        company_normalized="acme",
        discovered_at=discovered_at,
        status=status,
        posted_at=posted_at,
    )


async def _save(record: JobRecord, shared: MemorySession) -> None:
    async with PersistentUnitOfWork(shared) as uow:
        await uow.repositories.jobs.add(record)
        await uow.commit()


async def test_a_saved_job_is_readable_by_id(
    shared: MemorySession,
) -> None:
    record = _record()
    await _save(record, shared)
    async with PersistentUnitOfWork(shared) as uow:
        stored = await uow.repositories.jobs.get(record.id, candidate_id=_CANDIDATE)
    assert stored == record


async def test_get_by_fingerprint_finds_the_stored_job(
    shared: MemorySession,
) -> None:
    record = _record()
    await _save(record, shared)
    async with PersistentUnitOfWork(shared) as uow:
        stored = await uow.repositories.jobs.get_by_fingerprint(
            record.fingerprint, candidate_id=_CANDIDATE
        )
    assert stored == record


async def test_a_job_is_invisible_to_another_candidate(
    shared: MemorySession,
) -> None:
    record = _record()
    await _save(record, shared)
    async with PersistentUnitOfWork(shared) as uow:
        by_id = await uow.repositories.jobs.get(
            record.id, candidate_id=_OTHER_CANDIDATE
        )
        by_fingerprint = await uow.repositories.jobs.get_by_fingerprint(
            record.fingerprint, candidate_id=_OTHER_CANDIDATE
        )
    assert by_id is None
    assert by_fingerprint is None


async def test_a_duplicate_fingerprint_is_rejected_for_the_same_candidate(
    shared: MemorySession,
) -> None:
    await _save(_record(), shared)
    async with PersistentUnitOfWork(shared) as uow:
        with pytest.raises(PermanentError):
            await uow.repositories.jobs.add(
                _record(job_id="job-2", fingerprint="fp-1")
            )


async def test_the_same_fingerprint_is_allowed_for_a_different_candidate(
    shared: MemorySession,
) -> None:
    await _save(_record(), shared)
    other = _record(job_id="job-other", candidate=_OTHER_CANDIDATE)
    async with PersistentUnitOfWork(shared) as uow:
        await uow.repositories.jobs.add(other)
        await uow.commit()
    async with PersistentUnitOfWork(shared) as uow:
        stored = await uow.repositories.jobs.get(
            other.id, candidate_id=_OTHER_CANDIDATE
        )
    assert stored == other


async def test_list_by_status_filters_by_status_source_and_posted_since(
    shared: MemorySession,
) -> None:
    cutoff = datetime(2026, 2, 1, tzinfo=UTC)
    await _save(_record(fingerprint="fp-a", source="greenhouse"), shared)
    await _save(
        _record(
            fingerprint="fp-b",
            job_id="job-b",
            source="lever",
            posted_at=datetime(2026, 1, 15, tzinfo=UTC),
        ),
        shared,
    )
    await _save(
        _record(
            fingerprint="fp-c",
            job_id="job-c",
            source="greenhouse",
            posted_at=datetime(2026, 3, 1, tzinfo=UTC),
        ),
        shared,
    )
    await _save(
        _record(
            fingerprint="fp-d",
            job_id="job-d",
            status=JobStatus.EXPIRED,
            posted_at=datetime(2026, 3, 1, tzinfo=UTC),
        ),
        shared,
    )
    async with PersistentUnitOfWork(shared) as uow:
        page = await uow.repositories.jobs.list_by_status(
            candidate_id=_CANDIDATE,
            status=JobStatus.DISCOVERED,
            source="greenhouse",
            posted_since=cutoff,
        )
    assert [item.fingerprint for item in page.items] == ["fp-c"]
    assert page.has_more is False


async def test_list_by_status_paginates_with_a_cursor(
    shared: MemorySession,
) -> None:
    base = datetime(2026, 1, 1, tzinfo=UTC)
    await _save(
        _record(
            fingerprint="fp-1",
            job_id="job-1",
            discovered_at=base,
        ),
        shared,
    )
    await _save(
        _record(
            fingerprint="fp-2",
            job_id="job-2",
            discovered_at=base + timedelta(seconds=1),
        ),
        shared,
    )
    await _save(
        _record(
            fingerprint="fp-3",
            job_id="job-3",
            discovered_at=base + timedelta(seconds=2),
        ),
        shared,
    )
    async with PersistentUnitOfWork(shared) as uow:
        first = await uow.repositories.jobs.list_by_status(
            candidate_id=_CANDIDATE,
            status=JobStatus.DISCOVERED,
            limit=2,
        )
        assert [item.fingerprint for item in first.items] == ["fp-1", "fp-2"]
        assert first.has_more is True
        assert first.next_cursor is not None

        second = await uow.repositories.jobs.list_by_status(
            candidate_id=_CANDIDATE,
            status=JobStatus.DISCOVERED,
            cursor=Cursor.decode(first.next_cursor),
            limit=2,
        )
    assert [item.fingerprint for item in second.items] == ["fp-3"]
    assert second.has_more is False
    assert second.next_cursor is None


async def test_upsert_updates_the_existing_job_by_fingerprint(
    shared: MemorySession,
) -> None:
    await _save(_record(fingerprint="fp-1", title="Senior Engineer"), shared)
    updated = _record(
        fingerprint="fp-1",
        job_id="job-1",
        title="Staff Engineer",
        posted_at=datetime(2026, 2, 1, tzinfo=UTC),
    )
    async with PersistentUnitOfWork(shared) as uow:
        await uow.repositories.jobs.upsert(updated)
        await uow.commit()
    async with PersistentUnitOfWork(shared) as uow:
        stored = await uow.repositories.jobs.get_by_fingerprint(
            "fp-1", candidate_id=_CANDIDATE
        )
        count = len(
            await uow.repositories.jobs.list_by_status(
                candidate_id=_CANDIDATE, status=JobStatus.DISCOVERED, limit=500
            )
        )
    assert stored is not None
    assert stored.title == "Staff Engineer"
    assert stored.posted_at == updated.posted_at
    assert count == 1
