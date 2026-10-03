"""The SQL Job repository against Postgres (Docker-gated).

The behavioral twin of `tests/unit/domain/job/test_job_repository_contract.py`:
the same properties must hold over a real database, where the
`(candidate_id, fingerprint)` unique constraint — not the repository
code — is the dedup authority.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config.settings import Settings
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, JobId
from app.domain.common.pagination import Cursor
from app.domain.common.text_norm import JobStatus
from app.domain.ports import JobRecord
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork

pytestmark = [pytest.mark.integration, pytest.mark.slow]


@pytest.fixture(scope="module")
def migrated_db(settings: Settings) -> Iterator[str]:
    """Apply migrations through the real Alembic CLI, twice.

    Same fixture as `test_schema.py`: a subprocess because
    `env.py` calls `asyncio.run()`, and twice to prove the
    new `0006_job_spec_fields` revision is idempotent.
    """
    backend = Path(__file__).resolve().parents[2] / "backend"
    for attempt in (1, 2):
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=backend,
            capture_output=True,
            text=True,
            env={**os.environ, "APP_ENVIRONMENT": "test"},
        )
        assert result.returncode == 0, (
            f"alembic upgrade failed on attempt {attempt}:\n{result.stderr[-2000:]}"
        )
    yield settings.database.url


@pytest.fixture
async def uow(
    migrated_db: str, settings: Settings
) -> AsyncIterator[SqlAlchemyUnitOfWork]:
    """A UoW over the migrated database."""
    engine: AsyncEngine = build_engine(settings, dsn=migrated_db)
    try:
        yield SqlAlchemyUnitOfWork(engine=engine)
    finally:
        await engine.dispose()


def _candidate() -> CandidateId:
    """A unique candidate per test: the shared schema holds every test's rows."""
    return CandidateId(f"job-repo-{uuid.uuid4().hex[:12]}")


def _record(
    candidate: CandidateId,
    *,
    fingerprint: str = "fp-1",
    job_id: str | None = None,
    source: str = "greenhouse",
    status: JobStatus = JobStatus.DISCOVERED,
    posted_at: datetime | None = None,
    discovered_at: datetime = datetime(2026, 1, 1, tzinfo=UTC),
    title: str = "Senior Engineer",
) -> JobRecord:
    # The `jobs.id` column is a UUID, so the opaque `JobId`
    # must carry a UUID string at the persistence boundary.
    return JobRecord(
        id=JobId(job_id if job_id is not None else str(uuid.uuid4())),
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


async def _save(uow: SqlAlchemyUnitOfWork, record: JobRecord) -> None:
    async with uow:
        await uow.repositories.jobs.add(record)
        await uow.commit()


async def test_a_saved_job_is_readable_by_id(uow: SqlAlchemyUnitOfWork) -> None:
    candidate = _candidate()
    record = _record(candidate)
    await _save(uow, record)
    async with uow:
        stored = await uow.repositories.jobs.get(record.id, candidate_id=candidate)
    assert stored is not None
    assert stored.id == record.id
    assert stored.fingerprint == record.fingerprint
    assert stored.title == record.title
    assert stored.company_normalized == record.company_normalized
    assert stored.status == record.status
    assert stored.discovered_at == record.discovered_at


async def test_get_by_fingerprint_finds_the_stored_job(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    candidate = _candidate()
    record = _record(candidate)
    await _save(uow, record)
    async with uow:
        stored = await uow.repositories.jobs.get_by_fingerprint(
            record.fingerprint, candidate_id=candidate
        )
    assert stored is not None
    assert stored.id == record.id


async def test_a_job_is_invisible_to_another_candidate(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    candidate = _candidate()
    other = CandidateId(f"job-repo-{uuid.uuid4().hex[:12]}")
    record = _record(candidate)
    await _save(uow, record)
    async with uow:
        by_id = await uow.repositories.jobs.get(record.id, candidate_id=other)
        by_fingerprint = await uow.repositories.jobs.get_by_fingerprint(
            record.fingerprint, candidate_id=other
        )
    assert by_id is None
    assert by_fingerprint is None


async def test_a_duplicate_fingerprint_is_rejected_for_the_same_candidate(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    candidate = _candidate()
    await _save(uow, _record(candidate))
    with pytest.raises(PermanentError):
        async with uow:
            await uow.repositories.jobs.add(
                _record(candidate, fingerprint="fp-1")
            )


async def test_the_same_fingerprint_is_allowed_for_a_different_candidate(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    candidate = _candidate()
    other = CandidateId(f"job-repo-{uuid.uuid4().hex[:12]}")
    await _save(uow, _record(candidate))
    other_record = _record(other)
    await _save(uow, other_record)
    async with uow:
        stored = await uow.repositories.jobs.get(
            other_record.id, candidate_id=other
        )
    assert stored is not None
    assert stored.candidate_id == other


async def test_list_by_status_filters_by_status_source_and_posted_since(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    candidate = _candidate()
    cutoff = datetime(2026, 2, 1, tzinfo=UTC)
    await _save(uow, _record(candidate, fingerprint="fp-a", source="greenhouse"))
    await _save(
        uow,
        _record(
            candidate,
            fingerprint="fp-b",
            source="lever",
            posted_at=datetime(2026, 1, 15, tzinfo=UTC),
        ),
    )
    await _save(
        uow,
        _record(
            candidate,
            fingerprint="fp-c",
            source="greenhouse",
            posted_at=datetime(2026, 3, 1, tzinfo=UTC),
        ),
    )
    await _save(
        uow,
        _record(
            candidate,
            fingerprint="fp-d",
            status=JobStatus.EXPIRED,
            posted_at=datetime(2026, 3, 1, tzinfo=UTC),
        ),
    )
    async with uow:
        page = await uow.repositories.jobs.list_by_status(
            candidate_id=candidate,
            status=JobStatus.DISCOVERED,
            source="greenhouse",
            posted_since=cutoff,
        )
    assert [item.fingerprint for item in page.items] == ["fp-c"]
    assert page.has_more is False


async def test_list_by_status_paginates_with_a_cursor(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    candidate = _candidate()
    base = datetime(2026, 1, 1, tzinfo=UTC)
    for suffix in ("1", "2", "3"):
        await _save(
            uow,
            _record(
                candidate,
                fingerprint=f"fp-{suffix}",
                discovered_at=base + timedelta(seconds=int(suffix) - 1),
            ),
        )
    async with uow:
        first = await uow.repositories.jobs.list_by_status(
            candidate_id=candidate,
            status=JobStatus.DISCOVERED,
            limit=2,
        )
        assert [item.fingerprint for item in first.items] == ["fp-1", "fp-2"]
        assert first.has_more is True
        assert first.next_cursor is not None

        second = await uow.repositories.jobs.list_by_status(
            candidate_id=candidate,
            status=JobStatus.DISCOVERED,
            cursor=Cursor.decode(first.next_cursor),
            limit=2,
        )
    assert [item.fingerprint for item in second.items] == ["fp-3"]
    assert second.has_more is False
    assert second.next_cursor is None


async def test_upsert_updates_the_existing_job_by_fingerprint(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    candidate = _candidate()
    original = _record(candidate, fingerprint="fp-1", title="Senior Engineer")
    await _save(uow, original)
    updated = _record(
        candidate,
        fingerprint="fp-1",
        job_id=str(original.id),
        title="Staff Engineer",
        posted_at=datetime(2026, 2, 1, tzinfo=UTC),
    )
    async with uow:
        await uow.repositories.jobs.upsert(updated)
        await uow.commit()
    async with uow:
        stored = await uow.repositories.jobs.get_by_fingerprint(
            "fp-1", candidate_id=candidate
        )
        page = await uow.repositories.jobs.list_by_status(
            candidate_id=candidate, status=JobStatus.DISCOVERED, limit=500
        )
    assert stored is not None
    assert stored.title == "Staff Engineer"
    assert stored.posted_at == updated.posted_at
    assert len(page.items) == 1
