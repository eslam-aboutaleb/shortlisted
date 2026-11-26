"""The discovery audit counters, against the in-memory store.

`salary_unverified` is the number of postings kept because their
cross-currency floor could not be evaluated: not rejections, never
counted as such, and never silently dropped either — a candidate who set
a floor needs to know it went unchecked. Losing the counter made an
unwired process indistinguishable from an enforced one.

The same file replays a capped run through the store, because a replay
reports the shortlist the live run actually stored rather than one
derived from funnel arithmetic the cap invalidated.

The SQL twin is Docker-gated (`tests/integration/`): these are the
in-memory assertions, and the columns they round-trip are the ones the
SQL store and the migration add.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.application.job.discovery import DiscoverJobsUseCase
from app.domain.common.clock import FrozenClock, SequentialGenerator
from app.domain.common.ids import CandidateId
from app.domain.job_search.preferences import SearchLimits, SearchPreferences
from app.domain.ports import JobQuery, RawJob
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.repositories.in_memory.job_store import InMemoryJobStore
from app.infrastructure.db.repositories.in_memory.search_matrix import (
    InMemorySearchMatrixStore,
)
from app.infrastructure.db.repositories.in_memory.search_run import (
    InMemorySearchRunStore,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
CANDIDATE = CandidateId("candidate-1")
RUN_KEY = "run-2026-01-15"


class _Source:
    """A source returning one posting per call, with no salary."""

    name = "fake"

    def __init__(self, count: int, *, salary_raw: str | None = None) -> None:
        self._count = count
        self._salary_raw = salary_raw
        self.search_calls: list[JobQuery] = []

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return True

    async def search(self, query: JobQuery) -> list[RawJob]:
        self.search_calls.append(query)
        return [
            RawJob(
                source=self.name,
                external_id=f"ext-{index}",
                url=f"https://example.com/jobs/{index}",
                title=f"Engineer {index}",
                description_html="<p>Build things.</p>",
                company_raw=f"Company {index}",
                salary_raw=self._salary_raw,
                currency_raw="EGP" if self._salary_raw else None,
                posted_at=NOW - timedelta(days=1),
            )
            for index in range(self._count)
        ]

    async def get_job(self, job_url: str) -> RawJob:
        raise AssertionError("get_job is not part of the discovery path")

    async def supports_application(self) -> bool:
        return False

    async def close(self) -> None:
        return None


class _NoRateFX:
    """An FX provider that cannot quote, so a cross-currency floor is
    unverifiable and the posting is kept with a counter, not a
    rejection."""

    name = "no-rate"
    requires_credentials = False

    async def is_configured(self) -> bool:
        return True

    async def get_rate(self, base: str, quote: str) -> None:
        del base, quote
        return None

    async def supports(self, base: str, quote: str) -> bool:
        return False


class _EventBus:
    """An event bus recording every published event."""

    def __init__(self) -> None:
        self.events: list[Any] = []

    async def publish(self, event: Any) -> None:
        self.events.append(event)

    def subscribe(
        self,
        *,
        candidate_id: CandidateId,
        event_names: Sequence[str] | None = None,
    ) -> AsyncIterator[Any]:
        del candidate_id, event_names
        raise AssertionError("subscribe is not part of the discovery path")


async def _run(
    source: _Source,
    *,
    run_store: InMemorySearchRunStore,
    run_key: str = RUN_KEY,
    limits: SearchLimits | None = None,
    salary_floors: dict[tuple[str, str], int] | None = None,
) -> Any:
    use_case = DiscoverJobsUseCase(
        sources=(source,),
        fx_provider=_NoRateFX(),
        event_bus=_EventBus(),
        search_run_store=run_store,
        search_matrix_store=InMemorySearchMatrixStore(MemorySession()),
        job_store=InMemoryJobStore(MemorySession()),
        clock=FrozenClock(start=NOW),
        id_generator=SequentialGenerator(prefix="job"),
    )
    return await use_case.execute(
        candidate_id=CANDIDATE,
        preferences=SearchPreferences(
            included_roles=("Engineer",),
            limits=limits
            or SearchLimits(discover=50, shortlist=25, prepare=10, submit=5),
            salary_floors={("EGP", "YEAR"): 300000}
            if salary_floors is None
            else salary_floors,
        ),
        run_key=run_key,
    )


# ---------------------------------------------------------------------------
# salary_unverified
# ---------------------------------------------------------------------------


async def test_salary_unverified_round_trips_through_the_in_memory_store() -> None:
    session = MemorySession()
    store = InMemorySearchRunStore(session)
    source = _Source(1)

    summary = await _run(source, run_store=store)
    await session.commit()

    assert summary.salary_unverified == 1
    stored = await store.find_run(candidate_id=CANDIDATE, run_key=RUN_KEY)
    assert stored is not None
    assert stored["salary_unverified"] == 1


async def test_a_run_with_no_unverified_floor_stores_zero() -> None:
    """A posting whose salary is known and a candidate who set no floor
    leave nothing unchecked."""
    session = MemorySession()
    store = InMemorySearchRunStore(session)

    await _run(
        _Source(1, salary_raw="EGP 30,000/month"), run_store=store, salary_floors={}
    )
    await session.commit()

    stored = await store.find_run(candidate_id=CANDIDATE, run_key=RUN_KEY)
    assert stored is not None
    assert stored["salary_unverified"] == 0


async def test_the_store_applies_the_schema_defaults_to_the_new_counters() -> None:
    session = MemorySession()
    store = InMemorySearchRunStore(session)

    await store.insert_run(
        run={
            "candidate_id": str(CANDIDATE),
            "run_key": "bare",
            "preferences_hash": "hash-1",
            "window_start": NOW,
            "window_end": NOW,
        }
    )
    await session.commit()

    stored = await store.find_run(candidate_id=CANDIDATE, run_key="bare")
    assert stored is not None
    assert stored["salary_unverified"] == 0
    assert stored["jobs_shortlisted"] == 0


# ---------------------------------------------------------------------------
# The replay
# ---------------------------------------------------------------------------


async def test_a_replay_reports_the_shortlist_the_cap_produced() -> None:
    """Funnel arithmetic cannot recover a capped shortlist.

    Ten postings, nothing filtered, a shortlist cap of four: the live
    run shortlists four. A replay that recomputed
    `discovered - duplicates - filtered_out` would report ten, so the
    run stores the count it actually applied.
    """
    session = MemorySession()
    store = InMemorySearchRunStore(session)
    source = _Source(10)
    limits = SearchLimits(discover=50, shortlist=4, prepare=10, submit=5)

    first = await _run(source, run_store=store, limits=limits)
    await session.commit()

    assert first.shortlisted == 4
    assert first.discovered == 10
    assert first.filtered_out == 0
    assert first.duplicates == 0

    second = await _run(source, run_store=store, limits=limits)

    assert second.replayed is True
    assert second.shortlisted == 4
    assert second.discovered == 10
    # The source is not searched again on a replay.
    assert len(source.search_calls) == 1


async def test_the_run_window_records_the_since_the_sources_were_asked_about() -> None:
    """`window_start` is the `since` the matrix sent, not the run's own
    finish: a slow cycle must not silently shrink its own window."""
    session = MemorySession()
    store = InMemorySearchRunStore(session)

    await _run(_Source(1), run_store=store)
    await session.commit()

    stored = await store.find_run(candidate_id=CANDIDATE, run_key=RUN_KEY)
    assert stored is not None
    assert stored["window_start"] == NOW - timedelta(days=7)
    assert stored["window_end"] == NOW


async def test_a_replay_of_an_uncapped_run_reports_the_full_shortlist() -> None:
    session = MemorySession()
    store = InMemorySearchRunStore(session)
    source = _Source(3)

    await _run(source, run_store=store)
    await session.commit()

    replayed = await _run(source, run_store=store)

    assert replayed.shortlisted == 3
    assert replayed.discovered == 3
