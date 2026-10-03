"""Integration tests: the SQL Unit of Work persists to PostgreSQL.

These run against the compose PostgreSQL 16 + pgvector, like
`test_schema.py`, because the guarantee under test — a committed
write survives a brand-new transaction while an uncommitted one
does not — is a property of the transaction boundary, not of the
Python objects. The schema is applied through the real Alembic
CLI so the exact path `make migrate` uses is exercised.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.config.settings import Settings
from app.domain.candidate.career import CandidateProfile
from app.domain.common.ids import CandidateId

pytestmark = [pytest.mark.integration]

RUN_ID = uuid.uuid4().hex[:8]


@pytest.fixture(scope="module")
def migrated_db(settings: Settings) -> Iterator[str]:
    """Apply migrations through the real Alembic CLI."""
    import subprocess
    import sys

    backend = Path(__file__).resolve().parents[2] / "backend"
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=backend,
        capture_output=True,
        text=True,
        env={**os.environ, "APP_ENVIRONMENT": "test"},
    )
    assert result.returncode == 0, (
        f"alembic upgrade failed:\n{result.stderr[-2000:]}"
    )
    yield settings.database.url


@pytest.fixture
async def engine(migrated_db: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(migrated_db)
    try:
        yield engine
    finally:
        await engine.dispose()


def _profile(candidate_id: CandidateId) -> CandidateProfile:
    return CandidateProfile(
        candidate_id=candidate_id,
        full_name="Uow Integration",
        email="uow.integration@example.com",
        phone="+20 100 000 0000",
        location_city="Cairo",
        location_country="Egypt",
        headline="Backend engineer",
        summary="Exercises the unit of work.",
        links=("https://example.test/uow",),
        extracted_at=datetime(2026, 1, 15, tzinfo=UTC),
    )


async def _cleanup(engine: AsyncEngine, candidate_id: CandidateId) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            sa.text("delete from candidate_profiles where candidate_id = :cid"),
            {"cid": str(candidate_id)},
        )


async def test_a_committed_write_survives_a_new_uow(
    engine: AsyncEngine,
) -> None:
    from app.infrastructure.db.uow import SqlAlchemyUnitOfWork

    candidate_id = CandidateId(f"uow-persist-{RUN_ID}")
    profile = _profile(candidate_id)
    try:
        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            await uow.repositories.candidate_profiles.upsert(profile)
            await uow.commit()

        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            stored = await uow.repositories.candidate_profiles.get(candidate_id)
        assert stored is not None
        assert stored.full_name == profile.full_name
        assert stored.email == profile.email
        assert stored.headline == profile.headline
        assert stored.summary == profile.summary
    finally:
        await _cleanup(engine, candidate_id)


async def test_an_uncommitted_write_is_rolled_back(
    engine: AsyncEngine,
) -> None:
    from app.infrastructure.db.uow import SqlAlchemyUnitOfWork

    candidate_id = CandidateId(f"uow-rollback-{RUN_ID}")
    profile = _profile(candidate_id)
    try:
        with pytest.raises(RuntimeError, match="boom"):
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                await uow.repositories.candidate_profiles.upsert(profile)
                raise RuntimeError("boom")

        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            stored = await uow.repositories.candidate_profiles.get(candidate_id)
        assert stored is None
    finally:
        await _cleanup(engine, candidate_id)
