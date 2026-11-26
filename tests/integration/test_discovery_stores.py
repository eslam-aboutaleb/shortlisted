"""The SQL discovery stores against Postgres (Docker-gated).

The behavioral twins of the in-memory stores in
`tests/unit/infrastructure/test_in_memory_discovery_stores.py`:
the same properties must hold over a real database, where the
`search_runs.run_key` and `jobs.(candidate_id, fingerprint)`
unique constraints — not the store code — are the dedup
authorities.

Every test uses a unique `run_key`: the constraint is global,
not per-candidate, and the module's tests share one schema.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config.settings import Settings
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, JobId
from app.domain.common.text_norm import Seniority
from app.domain.job.job import Job, RemoteType
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.models import Job as JobModel
from app.infrastructure.db.models import (
    JobMatch as JobMatchModel,
)
from app.infrastructure.db.models import (
    SearchMatrixEntry as SearchMatrixEntryModel,
)
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork

pytestmark = [pytest.mark.integration, pytest.mark.slow]

WINDOW_START = datetime(2025, 12, 1, tzinfo=UTC)
WINDOW_END = datetime(2026, 1, 1, tzinfo=UTC)
DISCOVERED = datetime(2026, 1, 2, 9, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def migrated_db(settings: Settings) -> Iterator[str]:
    """Apply migrations through the real Alembic CLI, twice.

    Same fixture as `test_job_repository.py`: a subprocess because
    `env.py` calls `asyncio.run()`, and twice to prove the
    migration chain is idempotent.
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
    return CandidateId(f"discovery-{uuid.uuid4().hex[:12]}")


def _run(
    candidate: CandidateId | None = None, run_key: str | None = None
) -> dict[str, Any]:
    """A run mapping with a unique `run_key`."""
    return {
        "candidate_id": str(candidate if candidate is not None else _candidate()),
        "run_key": run_key if run_key is not None else f"run-{uuid.uuid4().hex[:12]}",
        "preferences_hash": "hash-1",
        "window_start": WINDOW_START,
        "window_end": WINDOW_END,
        "status": "COMPLETED",
        "jobs_discovered": 3,
        "jobs_deduplicated": 1,
        "jobs_filtered_out": 1,
    }


def _entry(role_family: str = "backend") -> dict[str, Any]:
    return {
        "role_family": role_family,
        "seniority": "SENIOR",
        "locations": ["Cairo"],
        "remote_only": False,
        "keywords": [role_family],
        "excluded_companies": [],
        "min_salary_egp_annual": 120000,
        "min_salary_usd_annual": None,
        "currency_floor_mode": "MAX",
        "is_active": True,
        "max_applications": 5,
    }


def _job(fingerprint: str, *, title: str = "Senior Engineer") -> Job:
    # The `jobs.id` column is a UUID, so the opaque `JobId`
    # must carry a UUID string at the persistence boundary.
    return Job(
        id=JobId(str(uuid.uuid4())),
        source="greenhouse",
        source_job_id=f"ext-{fingerprint}",
        title=title,
        company="Acme",
        company_normalized="acme",
        location=("Cairo", "Egypt"),
        remote_type=RemoteType.ONSITE,
        seniority=Seniority.SENIOR,
        description="Build distributed systems.",
        skills=("python",),
        job_url=f"https://acme.example/jobs/{fingerprint}",
        fingerprint=fingerprint,
    )


async def _matrix_rows(
    uow: SqlAlchemyUnitOfWork, candidate: CandidateId
) -> list[dict[str, Any]]:
    """The candidate's matrix rows as plain data.

    The attributes are read inside the transaction: a UoW that
    exits without `commit()` rolls back, and a rollback expires
    every ORM instance, so ORM rows must not outlive the block.
    """
    async with uow:
        rows = (
            (
                await uow.session.execute(
                    select(SearchMatrixEntryModel).where(
                        SearchMatrixEntryModel.candidate_id == str(candidate)
                    )
                )
            )
            .scalars()
            .all()
        )
        return [
            {
                "role_family": row.role_family,
                "seniority": row.seniority,
                "locations": list(row.locations),
                "remote_only": row.remote_only,
                "keywords": list(row.keywords),
                "excluded_companies": list(row.excluded_companies),
                "min_salary_egp_annual": row.min_salary_egp_annual,
                "min_salary_usd_annual": row.min_salary_usd_annual,
                "currency_floor_mode": row.currency_floor_mode,
                "is_active": row.is_active,
                "max_applications": row.max_applications,
            }
            for row in rows
        ]


async def _job_rows(
    uow: SqlAlchemyUnitOfWork, candidate: CandidateId
) -> list[dict[str, Any]]:
    """The candidate's jobs as plain data (see `_matrix_rows`)."""
    async with uow:
        rows = (
            (
                await uow.session.execute(
                    select(JobModel).where(JobModel.candidate_id == str(candidate))
                )
            )
            .scalars()
            .all()
        )
        return [
            {
                "id": str(row.id),
                "fingerprint": row.fingerprint,
                "title": row.title,
                "status": row.status,
                "discovered_at": row.discovered_at,
            }
            for row in rows
        ]


# ---------------------------------------------------------------------------
# SearchRunStore
# ---------------------------------------------------------------------------


async def test_insert_run_then_find_run_returns_the_row(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    candidate = _candidate()
    run = _run(candidate=candidate)
    async with uow:
        await uow.repositories.search_runs.insert_run(run=run)
        await uow.commit()
    async with uow:
        stored = await uow.repositories.search_runs.find_run(
            candidate_id=candidate, run_key=run["run_key"]
        )
    assert stored is not None
    assert stored["candidate_id"] == str(candidate)
    assert stored["run_key"] == run["run_key"]
    assert stored["preferences_hash"] == "hash-1"
    assert stored["window_start"] == WINDOW_START
    assert stored["window_end"] == WINDOW_END
    assert stored["status"] == "COMPLETED"
    assert stored["jobs_discovered"] == 3
    assert stored["jobs_deduplicated"] == 1
    assert stored["jobs_filtered_out"] == 1
    assert stored["error"] is None


async def test_find_run_returns_none_for_an_unknown_run_key(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    async with uow:
        stored = await uow.repositories.search_runs.find_run(
            candidate_id=_candidate(), run_key=f"run-{uuid.uuid4().hex[:12]}"
        )
    assert stored is None


async def test_find_last_run_returns_the_newest_window_end(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    """What the discovery carry reads: the latest cycle, not the first."""
    candidate = _candidate()
    older = _run(candidate=candidate)
    older["window_end"] = datetime(2026, 1, 1, tzinfo=UTC)
    newer = _run(candidate=candidate)
    newer["window_end"] = datetime(2026, 1, 2, tzinfo=UTC)
    async with uow:
        await uow.repositories.search_runs.insert_run(run=older)
        await uow.repositories.search_runs.insert_run(run=newer)
        await uow.commit()
    async with uow:
        stored = await uow.repositories.search_runs.find_last_run(
            candidate_id=candidate
        )
    assert stored is not None
    assert stored["run_key"] == newer["run_key"]


async def test_find_last_run_sees_only_the_candidate(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    mine = _candidate()
    theirs = _candidate()
    mine_run = _run(candidate=mine)
    mine_run["window_end"] = datetime(2026, 1, 1, tzinfo=UTC)
    theirs_run = _run(candidate=theirs)
    theirs_run["window_end"] = datetime(2026, 1, 3, tzinfo=UTC)
    async with uow:
        await uow.repositories.search_runs.insert_run(run=mine_run)
        await uow.repositories.search_runs.insert_run(run=theirs_run)
        await uow.commit()
    async with uow:
        stored = await uow.repositories.search_runs.find_last_run(candidate_id=mine)
        theirs_stored = await uow.repositories.search_runs.find_last_run(
            candidate_id=theirs
        )
    assert stored is not None
    assert stored["run_key"] == mine_run["run_key"]
    assert theirs_stored is not None
    assert theirs_stored["run_key"] == theirs_run["run_key"]


async def test_find_last_run_returns_none_without_one(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    async with uow:
        stored = await uow.repositories.search_runs.find_last_run(
            candidate_id=_candidate()
        )
    assert stored is None


async def test_the_overfetch_counters_round_trip_through_a_row(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    candidate = _candidate()
    run = _run(candidate=candidate)
    run.update({"jobs_fetched_raw": 42, "jobs_unique_live": 17, "discover_deficit": 8})
    async with uow:
        await uow.repositories.search_runs.insert_run(run=run)
        await uow.commit()
    async with uow:
        stored = await uow.repositories.search_runs.find_run(
            candidate_id=candidate, run_key=run["run_key"]
        )
    assert stored is not None
    assert stored["jobs_fetched_raw"] == 42
    assert stored["jobs_unique_live"] == 17
    assert stored["discover_deficit"] == 8


async def test_find_run_is_scoped_to_the_candidate(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    candidate = _candidate()
    run = _run(candidate=candidate)
    async with uow:
        await uow.repositories.search_runs.insert_run(run=run)
        await uow.commit()
    async with uow:
        stored = await uow.repositories.search_runs.find_run(
            candidate_id=_candidate(), run_key=run["run_key"]
        )
    assert stored is None


async def test_a_duplicate_run_key_is_rejected(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    candidate = _candidate()
    run = _run(candidate=candidate)
    async with uow:
        await uow.repositories.search_runs.insert_run(run=run)
        await uow.commit()
    with pytest.raises(PermanentError):
        async with uow:
            await uow.repositories.search_runs.insert_run(run=run)


async def test_a_duplicate_run_key_is_rejected_for_any_candidate(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    """The unique constraint is global, not per-candidate."""
    candidate = _candidate()
    run = _run(candidate=candidate)
    async with uow:
        await uow.repositories.search_runs.insert_run(run=run)
        await uow.commit()
    with pytest.raises(PermanentError):
        async with uow:
            await uow.repositories.search_runs.insert_run(
                run=_run(candidate=_candidate(), run_key=run["run_key"])
            )


# ---------------------------------------------------------------------------
# SearchMatrixStore
# ---------------------------------------------------------------------------


async def test_replace_matrix_persists_the_entries(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    candidate = _candidate()
    async with uow:
        await uow.repositories.search_matrix.replace_matrix(
            candidate_id=candidate, run_key="run-1", entries=[_entry()]
        )
        await uow.commit()
    rows = await _matrix_rows(uow, candidate)
    assert len(rows) == 1
    assert rows[0]["role_family"] == "backend"
    assert rows[0]["seniority"] == "SENIOR"
    assert rows[0]["locations"] == ["Cairo"]
    assert rows[0]["keywords"] == ["backend"]
    assert rows[0]["excluded_companies"] == []
    assert rows[0]["remote_only"] is False
    assert rows[0]["min_salary_egp_annual"] is not None
    assert float(rows[0]["min_salary_egp_annual"]) == 120000.0
    assert rows[0]["min_salary_usd_annual"] is None
    assert rows[0]["currency_floor_mode"] == "MAX"
    assert rows[0]["is_active"] is True
    assert rows[0]["max_applications"] == 5


async def test_replace_matrix_swaps_the_active_entries(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    candidate = _candidate()
    async with uow:
        await uow.repositories.search_matrix.replace_matrix(
            candidate_id=candidate, run_key="run-1", entries=[_entry("backend")]
        )
        await uow.commit()
    async with uow:
        await uow.repositories.search_matrix.replace_matrix(
            candidate_id=candidate, run_key="run-2", entries=[_entry("frontend")]
        )
        await uow.commit()
    rows = await _matrix_rows(uow, candidate)
    assert len(rows) == 2
    active = [row for row in rows if row["is_active"]]
    assert len(active) == 1
    assert active[0]["role_family"] == "frontend"
    assert active[0]["keywords"] == ["frontend"]


async def test_replace_matrix_is_scoped_to_the_candidate(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    candidate = _candidate()
    other = _candidate()
    async with uow:
        await uow.repositories.search_matrix.replace_matrix(
            candidate_id=candidate, run_key="run-1", entries=[_entry("backend")]
        )
        await uow.commit()
    async with uow:
        await uow.repositories.search_matrix.replace_matrix(
            candidate_id=other, run_key="run-1", entries=[_entry("data")]
        )
        await uow.commit()
    rows = await _matrix_rows(uow, candidate)
    assert [row["role_family"] for row in rows if row["is_active"]] == ["backend"]


# ---------------------------------------------------------------------------
# JobStore
# ---------------------------------------------------------------------------


async def test_save_discovered_persists_every_job(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    candidate = _candidate()
    async with uow:
        await uow.repositories.job_store.save_discovered(
            candidate_id=candidate,
            jobs=[_job("fp-1"), _job("fp-2")],
            discovered_at=DISCOVERED,
        )
        await uow.commit()
    rows = await _job_rows(uow, candidate)
    assert {row["fingerprint"] for row in rows} == {"fp-1", "fp-2"}
    assert all(row["status"] == "DISCOVERED" for row in rows)
    assert all(row["discovered_at"] == DISCOVERED for row in rows)


async def test_save_discovered_upserts_by_fingerprint(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    candidate = _candidate()
    async with uow:
        await uow.repositories.job_store.save_discovered(
            candidate_id=candidate, jobs=[_job("fp-1")], discovered_at=DISCOVERED
        )
        await uow.commit()
    async with uow:
        await uow.repositories.job_store.save_discovered(
            candidate_id=candidate,
            jobs=[_job("fp-1", title="Staff Engineer")],
            discovered_at=DISCOVERED,
        )
        await uow.commit()
    rows = await _job_rows(uow, candidate)
    assert len(rows) == 1
    assert rows[0]["title"] == "Staff Engineer"


async def test_save_discovered_allows_the_same_fingerprint_for_another_candidate(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    candidate = _candidate()
    other = _candidate()
    async with uow:
        await uow.repositories.job_store.save_discovered(
            candidate_id=candidate, jobs=[_job("fp-1")], discovered_at=DISCOVERED
        )
        await uow.commit()
    async with uow:
        await uow.repositories.job_store.save_discovered(
            candidate_id=other, jobs=[_job("fp-1")], discovered_at=DISCOVERED
        )
        await uow.commit()
    async with uow:
        rows = (
            (
                await uow.session.execute(
                    select(JobModel).where(
                        JobModel.fingerprint == "fp-1",
                        JobModel.candidate_id.in_([str(candidate), str(other)]),
                    )
                )
            )
            .scalars()
            .all()
        )
        candidates = {row.candidate_id for row in rows}
    assert candidates == {str(candidate), str(other)}


async def test_save_discovered_keeps_the_stored_id_across_cycles(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    """A re-seen posting keeps the id its row was written with.

    The regression this pins: the upsert used to rewrite `jobs.id`
    with the id the cycle minted, so re-discovering a posting that
    already had a fit analysis in `job_matches` violated
    `fk_job_matches_job_id_jobs` and took the whole cycle down.
    """
    candidate = _candidate()
    async with uow:
        first = await uow.repositories.job_store.save_discovered(
            candidate_id=candidate, jobs=[_job("fp-1")], discovered_at=DISCOVERED
        )
        await uow.commit()
    async with uow:
        second = await uow.repositories.job_store.save_discovered(
            candidate_id=candidate,
            jobs=[_job("fp-1", title="Staff Engineer")],
            discovered_at=DISCOVERED,
        )
        await uow.commit()
    rows = await _job_rows(uow, candidate)
    assert len(rows) == 1
    assert rows[0]["title"] == "Staff Engineer"
    assert str(second[0].id) == str(first[0].id)
    assert rows[0]["id"] == str(first[0].id)


async def test_save_discovered_next_to_its_own_analysis(
    uow: SqlAlchemyUnitOfWork,
) -> None:
    """Re-discovering a posting that has already been analysed.

    The end-to-end shape of the failure above: an analysis is stored
    for the posting, a later cycle re-discovers it, and the cycle
    must still commit — with one jobs row, one analysis, and the
    analysis pointing at that row.
    """
    candidate = _candidate()
    async with uow:
        stored = await uow.repositories.job_store.save_discovered(
            candidate_id=candidate, jobs=[_job("fp-1")], discovered_at=DISCOVERED
        )
        await uow.commit()
    job_id = uuid.UUID(str(stored[0].id))

    async with uow:
        row = (
            await uow.session.execute(
                select(JobMatchModel).where(JobMatchModel.job_id == job_id)
            )
        ).scalar_one_or_none()
        assert row is None
        uow.session.add(
            JobMatchModel(
                candidate_id=str(candidate),
                job_id=job_id,
                score=72.0,
                weighted_score=72.0,
                components={},
                strengths=[],
                gaps=[],
            )
        )
        await uow.commit()

    async with uow:
        again = await uow.repositories.job_store.save_discovered(
            candidate_id=candidate,
            jobs=[_job("fp-1", title="Staff Engineer")],
            discovered_at=DISCOVERED,
        )
        await uow.commit()

    async with uow:
        target_id = uuid.UUID(str(again[0].id))
        jobs = (
            (
                await uow.session.execute(
                    select(JobModel).where(JobModel.id == target_id)
                )
            )
            .scalars()
            .all()
        )
        matches = (
            (
                await uow.session.execute(
                    select(JobMatchModel).where(JobMatchModel.job_id == target_id)
                )
            )
            .scalars()
            .all()
        )
        assert len(jobs) == 1
        assert jobs[0].title == "Staff Engineer"
        assert len(matches) == 1
        assert str(matches[0].job_id) == str(again[0].id)
