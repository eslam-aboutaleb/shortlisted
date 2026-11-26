"""The in-memory discovery stores (spec §14, §66).

Unit doubles for the three pipeline store ports: the
same semantics the SQL implementations enforce, without
a database — global `run_key` uniqueness, a soft matrix
swap, and upsert-by-fingerprint for discovered jobs.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, JobId
from app.domain.common.text_norm import Seniority
from app.domain.job.job import Job, RemoteType
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.repositories.in_memory.job_store import InMemoryJobStore
from app.infrastructure.db.repositories.in_memory.search_matrix import (
    InMemorySearchMatrixStore,
)
from app.infrastructure.db.repositories.in_memory.search_run import (
    InMemorySearchRunStore,
)

pytestmark = pytest.mark.unit

CANDIDATE = CandidateId("unit-candidate")
OTHER = CandidateId("unit-other")
NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _run(run_key: str = "run-1", candidate: CandidateId = CANDIDATE) -> dict[str, Any]:
    return {
        "candidate_id": str(candidate),
        "run_key": run_key,
        "preferences_hash": "hash-1",
        "window_start": NOW,
        "window_end": NOW,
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


def _job(fingerprint: str = "fp-1", *, title: str = "Senior Engineer") -> Job:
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


# ---------------------------------------------------------------------------
# SearchRunStore
# ---------------------------------------------------------------------------


async def test_insert_run_then_find_run_returns_the_row() -> None:
    session = MemorySession()
    store = InMemorySearchRunStore(session)
    await store.insert_run(run=_run())
    await session.commit()
    stored = await store.find_run(candidate_id=CANDIDATE, run_key="run-1")
    assert stored is not None
    assert stored["candidate_id"] == str(CANDIDATE)
    assert stored["run_key"] == "run-1"
    assert stored["preferences_hash"] == "hash-1"
    assert stored["window_start"] == NOW
    assert stored["window_end"] == NOW
    assert stored["status"] == "COMPLETED"
    assert stored["jobs_discovered"] == 3
    assert stored["jobs_deduplicated"] == 1
    assert stored["jobs_filtered_out"] == 1
    assert stored["error"] is None


async def test_insert_run_applies_the_schema_defaults() -> None:
    session = MemorySession()
    store = InMemorySearchRunStore(session)
    await store.insert_run(
        run={
            "candidate_id": str(CANDIDATE),
            "run_key": "run-2",
            "preferences_hash": "hash-2",
            "window_start": NOW,
            "window_end": NOW,
        }
    )
    await session.commit()
    stored = await store.find_run(candidate_id=CANDIDATE, run_key="run-2")
    assert stored is not None
    assert stored["status"] == "RUNNING"
    assert stored["jobs_discovered"] == 0
    assert stored["jobs_deduplicated"] == 0
    assert stored["jobs_filtered_out"] == 0


async def test_find_run_returns_none_for_an_unknown_run_key() -> None:
    store = InMemorySearchRunStore(MemorySession())
    stored = await store.find_run(candidate_id=CANDIDATE, run_key="missing")
    assert stored is None


async def test_find_last_run_returns_the_newest_window_end() -> None:
    """What the discovery carry reads: the latest cycle, not the first."""
    session = MemorySession()
    store = InMemorySearchRunStore(session)
    older = _run(run_key="run-old")
    older["window_end"] = datetime(2026, 1, 1, tzinfo=UTC)
    newer = _run(run_key="run-new")
    newer["window_end"] = datetime(2026, 1, 2, tzinfo=UTC)
    await store.insert_run(run=older)
    await store.insert_run(run=newer)
    await session.commit()
    stored = await store.find_last_run(candidate_id=CANDIDATE)
    assert stored is not None
    assert stored["run_key"] == "run-new"


async def test_find_last_run_sees_only_the_candidate() -> None:
    session = MemorySession()
    store = InMemorySearchRunStore(session)
    mine = _run(run_key="mine")
    mine["window_end"] = datetime(2026, 1, 1, tzinfo=UTC)
    theirs = _run(run_key="theirs", candidate=OTHER)
    theirs["window_end"] = datetime(2026, 1, 3, tzinfo=UTC)
    await store.insert_run(run=mine)
    await store.insert_run(run=theirs)
    await session.commit()
    stored = await store.find_last_run(candidate_id=CANDIDATE)
    assert stored is not None
    assert stored["run_key"] == "mine"
    assert await store.find_last_run(candidate_id=OTHER) is not None


async def test_find_last_run_returns_none_without_one() -> None:
    store = InMemorySearchRunStore(MemorySession())
    assert await store.find_last_run(candidate_id=CANDIDATE) is None


async def test_the_store_satisfies_the_carry_port_the_worker_injects() -> None:
    """The worker passes `search_runs` as the discovery `carry`.

    A runtime_checkable protocol only fails at the isinstance here,
    so this is where a renamed or dropped method is caught rather
    than at the first cycle that needs last run's deficit.
    """
    from app.application.job.discovery import DiscoverCarryStore

    store = InMemorySearchRunStore(MemorySession())
    assert isinstance(store, DiscoverCarryStore)


async def test_the_overfetch_counters_round_trip_through_a_row() -> None:
    session = MemorySession()
    store = InMemorySearchRunStore(session)
    await store.insert_run(
        run={
            **_run(),
            "jobs_fetched_raw": 42,
            "jobs_unique_live": 17,
            "discover_deficit": 8,
        }
    )
    await session.commit()
    stored = await store.find_run(candidate_id=CANDIDATE, run_key="run-1")
    assert stored is not None
    assert stored["jobs_fetched_raw"] == 42
    assert stored["jobs_unique_live"] == 17
    assert stored["discover_deficit"] == 8


async def test_find_run_is_scoped_to_the_candidate() -> None:
    session = MemorySession()
    store = InMemorySearchRunStore(session)
    await store.insert_run(run=_run())
    await session.commit()
    stored = await store.find_run(candidate_id=OTHER, run_key="run-1")
    assert stored is None


async def test_a_duplicate_run_key_is_rejected() -> None:
    session = MemorySession()
    store = InMemorySearchRunStore(session)
    await store.insert_run(run=_run())
    await session.commit()
    with pytest.raises(PermanentError):
        await store.insert_run(run=_run())


async def test_a_duplicate_run_key_is_rejected_within_one_transaction() -> None:
    session = MemorySession()
    store = InMemorySearchRunStore(session)
    await store.insert_run(run=_run())
    with pytest.raises(PermanentError):
        await store.insert_run(run=_run())


async def test_a_duplicate_run_key_is_rejected_for_any_candidate() -> None:
    """The SQL constraint is global, so the double must be too."""
    session = MemorySession()
    store = InMemorySearchRunStore(session)
    await store.insert_run(run=_run())
    await session.commit()
    with pytest.raises(PermanentError):
        await store.insert_run(run=_run(candidate=OTHER))


# ---------------------------------------------------------------------------
# SearchMatrixStore
# ---------------------------------------------------------------------------


async def test_replace_matrix_stages_the_entries() -> None:
    session = MemorySession()
    store = InMemorySearchMatrixStore(session)
    await store.replace_matrix(
        candidate_id=CANDIDATE, run_key="run-1", entries=[_entry()]
    )
    await session.commit()
    rows = session.committed_rows("search_matrix_entries")
    assert len(rows) == 1
    assert rows[0]["candidate_id"] == str(CANDIDATE)
    assert rows[0]["role_family"] == "backend"
    assert rows[0]["seniority"] == "SENIOR"
    assert rows[0]["locations"] == ["Cairo"]
    assert rows[0]["keywords"] == ["backend"]
    assert rows[0]["min_salary_egp_annual"] == 120000
    assert rows[0]["max_applications"] == 5
    assert rows[0]["is_active"] is True


async def test_replace_matrix_swaps_the_active_entries() -> None:
    session = MemorySession()
    store = InMemorySearchMatrixStore(session)
    await store.replace_matrix(
        candidate_id=CANDIDATE, run_key="run-1", entries=[_entry("backend")]
    )
    await session.commit()
    await store.replace_matrix(
        candidate_id=CANDIDATE, run_key="run-2", entries=[_entry("frontend")]
    )
    await session.commit()
    rows = session.committed_rows("search_matrix_entries")
    assert len(rows) == 2
    active = [row for row in rows if row["is_active"]]
    assert len(active) == 1
    assert active[0]["role_family"] == "frontend"


async def test_replace_matrix_deactivates_staged_rows_too() -> None:
    session = MemorySession()
    store = InMemorySearchMatrixStore(session)
    await store.replace_matrix(
        candidate_id=CANDIDATE, run_key="run-1", entries=[_entry("backend")]
    )
    await store.replace_matrix(
        candidate_id=CANDIDATE, run_key="run-2", entries=[_entry("frontend")]
    )
    await session.commit()
    rows = session.committed_rows("search_matrix_entries")
    active = [row for row in rows if row["is_active"]]
    assert len(active) == 1
    assert active[0]["role_family"] == "frontend"


async def test_replace_matrix_is_scoped_to_the_candidate() -> None:
    session = MemorySession()
    store = InMemorySearchMatrixStore(session)
    await store.replace_matrix(
        candidate_id=CANDIDATE, run_key="run-1", entries=[_entry("backend")]
    )
    await session.commit()
    await store.replace_matrix(
        candidate_id=OTHER, run_key="run-1", entries=[_entry("data")]
    )
    await session.commit()
    mine = [
        row
        for row in session.committed_rows("search_matrix_entries")
        if row["candidate_id"] == str(CANDIDATE) and row["is_active"]
    ]
    assert [row["role_family"] for row in mine] == ["backend"]


# ---------------------------------------------------------------------------
# JobStore
# ---------------------------------------------------------------------------


async def test_save_discovered_stages_every_job() -> None:
    session = MemorySession()
    store = InMemoryJobStore(session)
    await store.save_discovered(
        candidate_id=CANDIDATE,
        jobs=[_job("fp-1"), _job("fp-2")],
        discovered_at=NOW,
    )
    await session.commit()
    rows = session.committed_rows("jobs")
    assert {row["fingerprint"] for row in rows} == {"fp-1", "fp-2"}
    assert {row["candidate_id"] for row in rows} == {str(CANDIDATE)}
    assert all(row["discovered_at"] == NOW for row in rows)


async def test_save_discovered_upserts_by_fingerprint() -> None:
    session = MemorySession()
    store = InMemoryJobStore(session)
    await store.save_discovered(
        candidate_id=CANDIDATE, jobs=[_job("fp-1")], discovered_at=NOW
    )
    await session.commit()
    await store.save_discovered(
        candidate_id=CANDIDATE,
        jobs=[_job("fp-1", title="Staff Engineer")],
        discovered_at=NOW,
    )
    await session.commit()
    rows = session.committed_rows("jobs")
    assert len(rows) == 1
    assert rows[0]["record"].title == "Staff Engineer"


async def test_save_discovered_allows_the_same_fingerprint_for_another_candidate() -> (
    None
):
    session = MemorySession()
    store = InMemoryJobStore(session)
    await store.save_discovered(
        candidate_id=CANDIDATE, jobs=[_job("fp-1")], discovered_at=NOW
    )
    await session.commit()
    await store.save_discovered(
        candidate_id=OTHER, jobs=[_job("fp-1")], discovered_at=NOW
    )
    await session.commit()
    rows = session.committed_rows("jobs")
    assert len(rows) == 2
    assert {row["candidate_id"] for row in rows} == {
        str(CANDIDATE),
        str(OTHER),
    }


async def test_save_discovered_reports_the_stored_identity() -> None:
    """What comes back is the id the row carries, not the one minted.

    The caller writes the fit analyses, and those are keyed by the
    posting's stored id. Returning the minted id instead would have
    the analysis point at a row that does not exist.
    """
    session = MemorySession()
    store = InMemoryJobStore(session)
    first = await store.save_discovered(
        candidate_id=CANDIDATE, jobs=[_job("fp-1")], discovered_at=NOW
    )
    await session.commit()
    second = await store.save_discovered(
        candidate_id=CANDIDATE,
        jobs=[_job("fp-1", title="Staff Engineer")],
        discovered_at=NOW,
    )
    await session.commit()
    assert str(second[0].id) == str(first[0].id)
    assert second[0].title == "Staff Engineer"
    rows = session.committed_rows("jobs")
    assert len(rows) == 1
    assert rows[0]["id"] == str(first[0].id)
