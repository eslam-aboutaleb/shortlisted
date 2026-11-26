"""The SQL Application repository and migration 0008 against Postgres.

Same properties as
`tests/unit/application/application/test_submission_controller.py`,
but over a real database and a real Alembic run, because two of them
are claims about Postgres rather than about Python:

* `submitted_at` must come from the confirmation payload's
  `captured_at`, which only a real column can prove;
* `failure_evidence` is a JSONB column that migration 0008 has to add
  and a downgrade has to remove;
* `get_by_idempotency_key` has to miss as reliably as it finds.

The migration itself is applied to a disposable container so the
upgrade/downgrade pair can be exercised without disturbing the shared
compose database the other integration modules use.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from app.config.settings import Settings
from app.domain.common.ids import ApplicationId, CandidateId, JobId
from app.domain.ports import ApplicationRecord, ApplicationStatus, OperationMode
from app.infrastructure.db.base import Base
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork

pytestmark = [pytest.mark.integration, pytest.mark.slow]

RUN_ID = uuid.uuid4().hex[:8]
CAPTURED_AT = datetime(2026, 3, 1, 9, 30, tzinfo=UTC)
BACKEND = Path(__file__).resolve().parents[2] / "backend"


# ---------------------------------------------------------------------------
# Fixtures: the shared compose database, and a throwaway one for migrations
# ---------------------------------------------------------------------------


def _alembic(target: str, dsn: str) -> subprocess.CompletedProcess[str]:
    """Run the real Alembic CLI, the way `make migrate` and CI do.

    The URL comes from `APP_DATABASE__URL`, which is what `env.py` reads
    through `Settings` - not `APP_TEST__DATABASE_URL`, which is a pytest
    convention this suite's own fixture layer applies, not a key the
    settings model maps.
    """
    return subprocess.run(
        [sys.executable, "-m", "alembic", *target.split()],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "APP_ENVIRONMENT": "test",
            "APP_DATABASE__URL": dsn,
            "APP_DATABASE__SYNC_URL": dsn.replace("+asyncpg", "+psycopg"),
        },
    )


@pytest.fixture(scope="module")
def migrated_db(settings: Settings) -> Iterator[str]:
    """Apply migrations through the real Alembic CLI, twice.

    Same fixture as `test_job_repository.py`: a subprocess because
    `env.py` calls `asyncio.run()`, and twice to prove the chain -
    `0008_application_failure_evidence` included - is idempotent.
    """
    for attempt in (1, 2):
        result = _alembic("upgrade head", settings.database.url)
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


@pytest.fixture
async def conn(migrated_db: str, settings: Settings) -> AsyncIterator[AsyncConnection]:
    """A raw connection, for asserting on columns."""
    engine: AsyncEngine = build_engine(settings, dsn=migrated_db)
    try:
        async with engine.connect() as connection:
            yield connection
    finally:
        await engine.dispose()


@pytest.fixture(scope="module")
def migration_container(postgres_container: str) -> Iterator[str]:
    """A disposable container already stamped at `0007_application_modes`.

    The schema comes from the models rather than from the migration
    chain, and the version table is stamped at the revision 0008
    revises. That isolates this revision: the point under test is what
    0008 adds and removes, and replaying the whole chain from an empty
    database would test every earlier revision too (`v0002` currently
    fails to replay from scratch - a separate defect, reported to main).
    """
    dsn = postgres_container.replace("postgresql+psycopg://", "postgresql+asyncpg://")
    asyncio.run(_create_schema(dsn))
    stamped = _alembic("stamp 0007_application_modes", dsn)
    assert stamped.returncode == 0, stamped.stderr[-2000:]
    yield dsn


async def _create_schema(dsn: str) -> None:
    """A pre-0008 schema: the models' tables, minus what 0008 adds.

    `Base.metadata` already carries `failure_evidence`, so it is dropped
    again here - the container has to start where 0007 left off, or the
    revision under test would find its own column already there.
    """
    from app.infrastructure.db import models  # noqa: F401  (registers every table)

    engine = create_async_engine(dsn)
    try:
        async with engine.begin() as connection:
            await connection.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector")
            await connection.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS pgcrypto")
            await connection.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS pg_trgm")
            await connection.run_sync(Base.metadata.create_all)
            await connection.exec_driver_sql(
                "ALTER TABLE applications DROP COLUMN failure_evidence"
            )
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# Row builders
# ---------------------------------------------------------------------------


def _candidate() -> CandidateId:
    """A unique candidate per test: the shared schema holds every test's rows."""
    return CandidateId(f"app-repo-{uuid.uuid4().hex[:12]}")


def _record(
    candidate: CandidateId,
    *,
    status: ApplicationStatus = ApplicationStatus.READY_FOR_REVIEW,
    idempotency_key: str = "idem-1",
) -> ApplicationRecord:
    return ApplicationRecord(
        id=ApplicationId(str(uuid.uuid4())),
        candidate_id=candidate,
        job_id=JobId(str(uuid.uuid4())),
        status=status,
        mode=OperationMode.REVIEW_AND_SUBMIT,
        idempotency_key=idempotency_key,
        attempt=1,
        submission_token=f"token-{uuid.uuid4().hex[:8]}",
        created_at=CAPTURED_AT,
        updated_at=CAPTURED_AT,
    )


def _confirmation() -> dict[str, Any]:
    """The payload `Confirmation.as_payload()` produces, EEO disposition included."""
    return {
        "url": "https://apply.example.test/apply/42/submitted",
        "captured_at": CAPTURED_AT.isoformat(),
        "text": "Application received",
        "screenshot": "storage://screenshots/confirmation.png",
        "approval": {
            "approved": True,
            "eeo_legal": "approved",
            "notes": "EEO block reviewed as shown",
        },
    }


async def _save(uow: SqlAlchemyUnitOfWork, record: ApplicationRecord) -> None:
    """Persist a record and its job, since `applications.job_id` is a FK."""
    async with uow:
        await uow.session.execute(
            sa.text(
                "insert into jobs (id, candidate_id, fingerprint, source, external_id, url, "
                "title, company, company_normalized, description_text, posted_at) "
                "values (:id, :cid, :fp, 'test', :ext, 'http://example.test/job', "
                "'Engineer', 'Acme', 'acme', 'description', now())"
            ),
            {
                "id": str(record.job_id),
                "cid": str(record.candidate_id),
                "fp": f"fp-{uuid.uuid4().hex[:12]}",
                "ext": f"ext-{uuid.uuid4().hex[:12]}",
            },
        )
        await uow.repositories.applications.create(record)
        await uow.commit()


async def _column(conn: AsyncConnection, name: str) -> bool:
    result = await conn.execute(
        sa.text(
            "select 1 from information_schema.columns "
            "where table_name = 'applications' and column_name = :name "
            "and table_schema = current_schema()"
        ),
        {"name": name},
    )
    return result.scalar_one_or_none() is not None


async def _migrated_column(dsn: str, name: str) -> bool:
    """Whether a column exists, seen on a connection opened just now.

    A connection held across an `alembic` subprocess keeps its first
    transaction's snapshot, so a DDL run by another process stays
    invisible to it.
    """
    engine = create_async_engine(dsn)
    try:
        async with engine.connect() as connection:
            return await _column(connection, name)
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# The migration
# ---------------------------------------------------------------------------


async def test_0008_adds_the_failure_evidence_column(conn: AsyncConnection) -> None:
    assert await _column(conn, "failure_evidence") is True


async def test_the_migration_upgrade_and_downgrade_both_work(
    migration_container: str,
) -> None:
    """The revision is reversible, proved against a database of its own.

    Reversing on the shared compose database would drop the column out
    from under whichever other integration module is running, so the
    downgrade runs against a disposable container left at the tested revision.
    """
    upgraded = _alembic("upgrade 0008_failure_evidence", migration_container)
    assert upgraded.returncode == 0, upgraded.stderr[-2000:]
    assert await _migrated_column(migration_container, "failure_evidence") is True

    downgraded = _alembic("downgrade 0007_application_modes", migration_container)
    assert downgraded.returncode == 0, downgraded.stderr[-2000:]
    assert await _migrated_column(migration_container, "failure_evidence") is False

    restored = _alembic("upgrade 0008_failure_evidence", migration_container)
    assert restored.returncode == 0, restored.stderr[-2000:]
    assert await _migrated_column(migration_container, "failure_evidence") is True


# ---------------------------------------------------------------------------
# submitted_at
# ---------------------------------------------------------------------------


async def test_submitted_at_comes_from_the_confirmation_captured_at(
    uow: SqlAlchemyUnitOfWork, conn: AsyncConnection
) -> None:
    candidate = _candidate()
    record = _record(candidate, status=ApplicationStatus.SUBMITTING)
    await _save(uow, record)

    async with uow:
        won = await uow.repositories.applications.compare_and_set_submitted(
            record.id,
            expected_status=ApplicationStatus.SUBMITTING,
            submission_token=record.submission_token,
            confirmation=_confirmation(),
        )
        assert won is True
        await uow.commit()

    row = (
        await conn.execute(
            sa.text(
                "select status, submitted_at, status_changed_at, confirmation_evidence "
                "from applications where id = :id"
            ),
            {"id": str(record.id)},
        )
    ).one()
    status, submitted_at, status_changed_at, evidence = row
    assert status == "SUBMITTED"
    # The instant the vendor's confirmation was captured, not the write.
    assert submitted_at == CAPTURED_AT
    assert status_changed_at == CAPTURED_AT
    assert evidence["approval"]["eeo_legal"] == "approved"


async def test_a_submitted_row_without_a_timestamp_stays_null(
    uow: SqlAlchemyUnitOfWork, conn: AsyncConnection
) -> None:
    """No capture time in the evidence means no invented one in the column."""
    candidate = _candidate()
    record = _record(candidate, status=ApplicationStatus.SUBMITTING)
    await _save(uow, record)

    async with uow:
        won = await uow.repositories.applications.compare_and_set_submitted(
            record.id,
            expected_status=ApplicationStatus.SUBMITTING,
            submission_token=record.submission_token,
            confirmation={"url": "https://apply.example.test/submitted"},
        )
        assert won is True
        await uow.commit()

    submitted_at = (
        await conn.execute(
            sa.text("select submitted_at from applications where id = :id"),
            {"id": str(record.id)},
        )
    ).scalar_one()
    assert submitted_at is None


# ---------------------------------------------------------------------------
# failure evidence
# ---------------------------------------------------------------------------


async def test_the_failure_evidence_round_trips(
    uow: SqlAlchemyUnitOfWork, conn: AsyncConnection
) -> None:
    """Spec §44: a failed application keeps the screenshot, the DOM and the error."""
    candidate = _candidate()
    record = _record(candidate)
    await _save(uow, record)
    evidence = {
        "error": "the review page offered no submit control",
        "failed_at": CAPTURED_AT.isoformat(),
        "screenshot": "storage://screenshots/failure.png",
        "dom": "<html><body><form>apply</form></body></html>",
    }

    async with uow:
        await uow.repositories.applications.record_failure_evidence(
            record.id,
            evidence=evidence,
            error="the review page offered no submit control",
        )
        await uow.commit()

    stored, error = (
        await conn.execute(
            sa.text("select failure_evidence, error from applications where id = :id"),
            {"id": str(record.id)},
        )
    ).one()
    assert stored == evidence
    # The same message in plain text, so an operator need not read JSON.
    assert error == "the review page offered no submit control"


async def test_recording_the_evidence_of_a_missing_application_is_not_an_error(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    """Best effort: a row that is gone has nothing left to explain."""
    async with uow:
        await uow.repositories.applications.record_failure_evidence(
            ApplicationId(str(uuid.uuid4())),
            evidence={"error": "boom"},
            error="boom",
        )


async def test_the_evidence_does_not_change_the_status(
    uow: SqlAlchemyUnitOfWork, conn: AsyncConnection
) -> None:
    """The state machine owns the status; the evidence never moves it."""
    candidate = _candidate()
    record = _record(candidate)
    await _save(uow, record)

    async with uow:
        await uow.repositories.applications.record_failure_evidence(
            record.id,
            evidence={"error": "boom"},
            error="boom",
        )
        await uow.commit()

    status = (
        await conn.execute(
            sa.text("select status from applications where id = :id"),
            {"id": str(record.id)},
        )
    ).scalar_one()
    assert status == "READY_FOR_REVIEW"


# ---------------------------------------------------------------------------
# get_by_idempotency_key
# ---------------------------------------------------------------------------


async def test_get_by_idempotency_key_finds_the_stored_application(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    candidate = _candidate()
    record = _record(candidate, idempotency_key=f"idem-{RUN_ID}")
    await _save(uow, record)

    async with uow:
        found = await uow.repositories.applications.get_by_idempotency_key(
            candidate_id=candidate,
            idempotency_key=record.idempotency_key,
        )

    assert found is not None
    assert found.id == record.id
    assert found.job_id == record.job_id


async def test_get_by_idempotency_key_misses_for_another_candidate(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    """Tenancy is per candidate, so an unscoped hit would leak a row."""
    owner = _candidate()
    record = _record(owner, idempotency_key=f"idem-{RUN_ID}")
    await _save(uow, record)

    async with uow:
        found = await uow.repositories.applications.get_by_idempotency_key(
            candidate_id=_candidate(),
            idempotency_key=record.idempotency_key,
        )

    assert found is None


async def test_get_by_idempotency_key_misses_for_an_unknown_key(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    candidate = _candidate()
    record = _record(candidate, idempotency_key=f"idem-{RUN_ID}")
    await _save(uow, record)

    async with uow:
        found = await uow.repositories.applications.get_by_idempotency_key(
            candidate_id=candidate,
            idempotency_key="a-key-nobody-used",
        )

    assert found is None
