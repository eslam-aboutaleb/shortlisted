"""Discovery overfetch and quota rollover (plan 28).

One cycle may fetch wider than the discover cap without ever lowering a
threshold: `SearchLimits.overfetch_factor` multiplies the per-source
limit for the sources that cost nothing per request, and the capacity a
cycle leaves unspent is recorded on its run row so the next one may
spend it.

The suite pins the four things that would otherwise be guesswork:

* **per-source widening.** A zero-auth source is asked for
  `factor` times the cap; a metered source is asked for the cap. The
  real SerpAPI adapter runs here, so the claim "its billed page budget
  is untouched" is measured in HTTP requests rather than asserted.
* **no threshold moves.** A posting found through a widened query runs
  the same salary policy, the same hard filters, the same liveness probe
  and the same shortlist cap as one found through the plain query.
* **rollover arithmetic.** The carry is added, bounded by `MAX_DISCOVER`,
  and reset once it is spent.
* **idempotent replay.** A replayed run reads the recorded outcome and
  changes nothing: no second search, no second carry applied, no second
  deficit written.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest

from app.application.job.discovery import (
    DISCOVER_DEFICIT,
    DiscoverCarryStore,
    DiscoverJobsUseCase,
    DiscoverySummary,
    discover_deficit,
    effective_discover_cap,
)
from app.domain.common.clock import FrozenClock, SequentialGenerator
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId
from app.domain.job.events import ScoreOutcome
from app.domain.job.job import Job
from app.domain.job_search.preferences import (
    MAX_DISCOVER,
    SearchLimits,
    SearchPreferences,
)
from app.domain.ports import DomainEvent, FXRate, JobQuery, JobRecord, RawJob
from app.infrastructure.db.mappers.job import job_to_record
from app.infrastructure.sources.serpapi import PAGE_SIZE, SerpApiGoogleJobsSource

pytestmark = pytest.mark.unit

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
CANDIDATE = CandidateId("candidate-1")
RUN_KEY = "run-2026-01-15"


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeSource:
    """A job source that records the queries it was sent."""

    name = "fake_zero_auth"

    def __init__(self, jobs: list[RawJob] | None = None) -> None:
        self._jobs = jobs or []
        self.search_calls: list[JobQuery] = []

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return True

    async def search(self, query: JobQuery) -> list[RawJob]:
        self.search_calls.append(query)
        return list(self._jobs)

    async def get_job(self, job_url: str) -> RawJob:
        raise AssertionError("get_job is not part of the discovery path")

    async def supports_application(self) -> bool:
        return False

    async def close(self) -> None:
        return None


class MeteredFakeSource(FakeSource):
    """A source whose every page costs money — needs a credential."""

    name = "fake_metered"

    @property
    def requires_credentials(self) -> bool:
        return True


class RecordingMeteredSource:
    """The real SerpAPI adapter behind a recorder.

    A `JobSource` port has no way to ask what limit it was handed, so
    the wrapper keeps the query and delegates: the limit the pipeline
    computed is observable, and the pagination that runs is the
    adapter's own, unmodified.
    """

    name = "serpapi_google_jobs"

    def __init__(self, inner: SerpApiGoogleJobsSource) -> None:
        self._inner = inner
        self.search_calls: list[JobQuery] = []

    @property
    def requires_credentials(self) -> bool:
        return True

    async def is_configured(self) -> bool:
        return await self._inner.is_configured()

    async def search(self, query: JobQuery) -> list[RawJob]:
        self.search_calls.append(query)
        return await self._inner.search(query)

    async def get_job(self, job_url: str) -> RawJob:
        return await self._inner.get_job(job_url)

    async def supports_application(self) -> bool:
        return await self._inner.supports_application()

    async def close(self) -> None:
        await self._inner.close()


class FakeEventBus:
    def __init__(self) -> None:
        self.events: list[DomainEvent] = []

    async def publish(self, event: DomainEvent) -> None:
        self.events.append(event)

    def subscribe(
        self,
        *,
        candidate_id: CandidateId,
        event_names: Sequence[str] | None = None,
    ) -> AsyncIterator[DomainEvent]:
        del candidate_id, event_names
        raise AssertionError("subscribe is not part of the discovery path")


class FakeSearchRunStore:
    """`search_runs` persistence with the real uniqueness rule."""

    def __init__(self) -> None:
        self.runs: dict[tuple[str, str], dict[str, Any]] = {}
        self.inserted: list[dict[str, Any]] = []

    async def find_run(
        self, *, candidate_id: CandidateId, run_key: str
    ) -> Mapping[str, Any] | None:
        return self.runs.get((str(candidate_id), run_key))

    async def find_last_run(self, *, candidate_id: CandidateId) -> Mapping[str, Any] | None:
        """The candidate's most recent run — the carry's source of truth."""
        rows = [row for (owner, _), row in self.runs.items() if owner == str(candidate_id)]
        return rows[-1] if rows else None

    async def insert_run(self, *, run: Mapping[str, Any]) -> None:
        key = (str(run["candidate_id"]), str(run["run_key"]))
        if key in self.runs:
            raise PermanentError("a search_runs row already exists for this run_key")
        self.runs[key] = dict(run)
        self.inserted.append(dict(run))


class FakeSearchMatrixStore:
    def __init__(self) -> None:
        self.replacements: list[tuple[str, str, list[dict[str, Any]]]] = []

    async def replace_matrix(
        self,
        *,
        candidate_id: CandidateId,
        run_key: str,
        entries: Sequence[Mapping[str, Any]],
    ) -> None:
        self.replacements.append((str(candidate_id), run_key, [dict(entry) for entry in entries]))


class FakeJobStore:
    def __init__(self) -> None:
        self.saved: list[list[Job]] = []

    async def save_discovered(
        self,
        *,
        candidate_id: CandidateId,
        jobs: Sequence[Job],
        discovered_at: datetime,
    ) -> list[JobRecord]:
        self.saved.append(list(jobs))
        return [
            job_to_record(job, candidate_id=candidate_id, discovered_at=discovered_at)
            for job in jobs
        ]


class FakeScorer:
    def __init__(self, score: int = 80) -> None:
        self.fixed_score = score
        self.calls: list[Job] = []

    async def score(self, job: Job, *, preferences: SearchPreferences) -> ScoreOutcome:
        del preferences
        self.calls.append(job)
        return ScoreOutcome(score=self.fixed_score)


class FakeFXRateProvider:
    name = "fake-fx"

    @property
    def requires_credentials(self) -> bool:
        return False

    async def get_rate(self, base: str, quote: str) -> FXRate | None:
        return FXRate(
            base=base,
            quote=quote,
            rate=Decimal("48"),
            rate_timestamp=NOW,
            source=self.name,
            fetched_at=NOW,
        )

    async def supports(self, base: str, quote: str) -> bool:
        return True


class RecordingCarry:
    """A `DiscoverCarryStore` over one mutable row, counting every read."""

    def __init__(self, deficit: int | None) -> None:
        self.deficit = deficit
        self.reads = 0

    async def find_last_run(self, *, candidate_id: CandidateId) -> Mapping[str, Any] | None:
        del candidate_id
        self.reads += 1
        if self.deficit is None:
            return None
        return {"run_key": "previous-run", DISCOVER_DEFICIT: self.deficit}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _raw_job(
    *,
    index: int = 0,
    title: str = "Senior AI Engineer",
    company: str = "Acme",
    url: str | None = None,
    salary_raw: str | None = None,
    currency_raw: str | None = None,
    posted_at: datetime | None = None,
) -> RawJob:
    return RawJob(
        source="fake_zero_auth",
        external_id=f"ext-{index}",
        url=url or f"https://example.com/jobs/{index}",
        title=title,
        description_html="<p>Build the AI platform.</p>",
        company_raw=company,
        location_raw="Cairo, Egypt",
        salary_raw=salary_raw,
        currency_raw=currency_raw,
        posted_at=posted_at if posted_at is not None else NOW - timedelta(days=1),
        employment_type="FULL_TIME",
        raw={"index": index},
    )


def _prefs(**overrides: object) -> SearchPreferences:
    fields: dict[str, object] = {
        "included_roles": ("AI Engineer",),
        "limits": SearchLimits(discover=50, shortlist=25, prepare=10, submit=5),
    }
    fields.update(overrides)
    return SearchPreferences(**fields)  # type: ignore[arg-type]


class Harness:
    """The use case wired to fakes, with every fake reachable."""

    def __init__(self, *sources: Any, **overrides: Any) -> None:
        self.bus = FakeEventBus()
        self.run_store = FakeSearchRunStore()
        self.matrix_store = FakeSearchMatrixStore()
        self.job_store = FakeJobStore()
        fields: dict[str, Any] = {
            "sources": tuple(sources),
            "fx_provider": FakeFXRateProvider(),
            "event_bus": self.bus,
            "search_run_store": self.run_store,
            "search_matrix_store": self.matrix_store,
            "job_store": self.job_store,
            "clock": FrozenClock(start=NOW),
            "id_generator": SequentialGenerator(prefix="job"),
        }
        fields.update(overrides)
        self.use_case = DiscoverJobsUseCase(**fields)

    async def run(self, *, run_key: str = RUN_KEY, **preferences: Any) -> DiscoverySummary:
        return await self.use_case.execute(
            candidate_id=CANDIDATE,
            preferences=_prefs(**preferences),
            run_key=run_key,
        )


class _Sleeper:
    """Records delays instead of sleeping."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


def _serpapi(*, handler: Any, requests: list[int]) -> SerpApiGoogleJobsSource:
    """A SerpAPI source with pacing off and every clock pinned.

    `requests` is an out-parameter the transport appends each served
    page to, so a test can count the billed calls without reaching into
    the adapter.
    """

    def counting(request: httpx.Request) -> httpx.Response:
        del request
        requests.append(1)
        return handler()

    sleeper = _Sleeper()
    return SerpApiGoogleJobsSource(
        "test-key",
        client=httpx.AsyncClient(transport=httpx.MockTransport(counting)),
        clock=lambda: NOW,
        jitter=lambda: 0.5,
        sleeper=sleeper,
        rate_limit_per_host_rps=0,
    )


def _full_google_page(tag: str, page: int = 0) -> httpx.Response:
    """One full Google Jobs page, every result mapping to a distinct posting.

    `page` keeps the URLs distinct between pages, which is what a real
    provider does: an adapter that saw the same URLs twice would stop on
    its "this page mapped nothing new" rule before it ever reached the
    cap.
    """
    items = [
        {
            "job_id": f"{tag}-{page}-{index}",
            "title": f"Role {tag} {page} {index}",
            "company_name": "Example",
            "location": "Egypt",
            "link": f"https://jobs.example.test/{tag}/{page}/{index}",
            "detected_extensions": {"posted_at": "1 day ago"},
        }
        for index in range(PAGE_SIZE)
    ]
    return httpx.Response(200, json={"jobs_results": items})


# ---------------------------------------------------------------------------
# The pure arithmetic
# ---------------------------------------------------------------------------


class TestCapArithmetic:
    def test_the_carry_port_is_structural(self) -> None:
        # A repository needs only this one method to serve as the carry:
        # the port is satisfied by shape, not by inheritance.
        assert isinstance(RecordingCarry(deficit=10), DiscoverCarryStore)
        assert isinstance(FakeSearchRunStore(), DiscoverCarryStore)

    def test_no_carry_returns_the_cap_untouched(self) -> None:
        assert effective_discover_cap(50, carried_deficit=0) == 50

    def test_a_negative_carry_is_ignored(self) -> None:
        assert effective_discover_cap(50, carried_deficit=-10) == 50

    def test_a_carry_is_added_to_the_cap(self) -> None:
        assert effective_discover_cap(50, carried_deficit=20) == 70

    def test_a_carry_never_pushes_the_cap_past_max_discover(self) -> None:
        assert effective_discover_cap(500, carried_deficit=500) == MAX_DISCOVER
        assert effective_discover_cap(490, carried_deficit=100) == MAX_DISCOVER

    def test_a_shortfall_is_the_carry(self) -> None:
        assert discover_deficit(70, 40) == 30

    def test_a_full_cycle_records_no_carry(self) -> None:
        assert discover_deficit(50, 50) == 0

    def test_a_cycle_that_over_delivers_records_nothing(self) -> None:
        # Capacity never accumulates across several well-filled runs.
        assert discover_deficit(50, 500) == 0


# ---------------------------------------------------------------------------
# Per-source effective limits
# ---------------------------------------------------------------------------


class TestPerSourceLimits:
    async def test_a_zero_auth_source_is_asked_for_the_multiplied_cap(self) -> None:
        source = FakeSource(jobs=[_raw_job(index=1)])
        harness = Harness(source)

        await harness.run(limits=SearchLimits(discover=50, overfetch_factor=1.4))

        assert [call.limit for call in source.search_calls] == [70]

    async def test_a_metered_source_is_asked_for_the_plain_cap(self) -> None:
        requests: list[int] = []

        def distinct_pages() -> httpx.Response:
            return _full_google_page("billed", len(requests))

        serpapi = RecordingMeteredSource(_serpapi(handler=distinct_pages, requests=requests))
        harness = Harness(serpapi)

        await harness.run(
            limits=SearchLimits(discover=20, shortlist=25, overfetch_factor=2.0),
        )

        assert [call.limit for call in serpapi.search_calls] == [20]

    async def test_each_source_gets_the_limit_its_own_cost_justifies(self) -> None:
        zero_auth = FakeSource(jobs=[_raw_job(index=1)])
        metered = MeteredFakeSource(jobs=[_raw_job(index=2, company="Other")])
        harness = Harness(zero_auth, metered)

        await harness.run(
            limits=SearchLimits(discover=25, shortlist=25, overfetch_factor=1.6),
        )

        assert [call.limit for call in zero_auth.search_calls] == [40]
        assert [call.limit for call in metered.search_calls] == [25]

    async def test_a_default_factor_widens_nothing(self) -> None:
        source = FakeSource(jobs=[_raw_job(index=1)])
        harness = Harness(source)

        await harness.run(limits=SearchLimits(discover=50))

        assert [call.limit for call in source.search_calls] == [50]

    async def test_the_widened_limit_stays_under_max_discover(self) -> None:
        source = FakeSource(jobs=[_raw_job(index=1)])
        harness = Harness(source)

        await harness.run(limits=SearchLimits(discover=MAX_DISCOVER, overfetch_factor=2.0))

        assert [call.limit for call in source.search_calls] == [MAX_DISCOVER]


class TestMeteredPageBudget:
    """A metered source's billed page budget must not move."""

    @staticmethod
    async def _run(factor: float, discover: int) -> tuple[list[int], list[int], DiscoverySummary]:
        """One cycle against the real adapter, returning limits and page calls."""
        requests: list[int] = []

        def distinct_pages() -> httpx.Response:
            page = len(requests)
            return _full_google_page("billed", page)

        serpapi = RecordingMeteredSource(_serpapi(handler=distinct_pages, requests=requests))
        summary = await Harness(serpapi).run(
            limits=SearchLimits(discover=discover, shortlist=25, overfetch_factor=factor),
        )
        return [call.limit for call in serpapi.search_calls], requests, summary

    async def test_serpapi_makes_the_same_requests_at_every_factor(self) -> None:
        # Twenty postings is two pages of PAGE_SIZE. Widening the request
        # to forty would have bought four billed pages and nothing else.
        plain_limits, plain_requests, plain = await self._run(1.0, 20)
        widened_limits, widened_requests, widened = await self._run(2.0, 20)

        assert plain_limits == [20]
        assert widened_limits == [20]
        assert len(plain_requests) == 2
        assert len(widened_requests) == 2
        assert plain.raw == widened.raw == 20

    async def test_serpapi_still_stops_at_the_cap_it_was_given(self) -> None:
        # A cap that is not a page multiple still costs the same number
        # of billed pages at every factor: ten postings arrive on the
        # first page, and the second page pushes the total past the cap
        # the adapter was handed.
        plain_limits, plain_requests, plain = await self._run(1.0, 15)
        widened_limits, widened_requests, widened = await self._run(2.0, 15)

        assert plain_limits == [15]
        assert widened_limits == [15]
        assert len(plain_requests) == 2
        assert len(widened_requests) == 2
        # The adapter's own early stop at `len(jobs) >= query.limit`, so
        # the widened factor would have been visible as more raw postings
        # as well as more pages.
        assert plain.raw == widened.raw == 15

    async def test_the_adapter_would_have_cost_more_had_it_been_widened(self) -> None:
        # The control that makes the two above mean something: the same
        # zero-auth adapter *is* widened, and does fetch more pages.
        plain_limits, plain_requests, _ = await self._run(1.0, 20)

        zero_auth_requests: list[int] = []

        def distinct_pages() -> httpx.Response:
            page = len(zero_auth_requests)
            return _full_google_page("free", page)

        inner = _serpapi(handler=distinct_pages, requests=zero_auth_requests)

        class ZeroAuthSerpApi:
            """The same adapter, minus the credential the bill hangs on."""

            name = inner.name

            def __init__(self, source: SerpApiGoogleJobsSource) -> None:
                self._source = source
                self.search_calls: list[JobQuery] = []

            @property
            def requires_credentials(self) -> bool:
                return False

            async def is_configured(self) -> bool:
                return await self._source.is_configured()

            async def search(self, query: JobQuery) -> list[RawJob]:
                self.search_calls.append(query)
                return await self._source.search(query)

            async def get_job(self, job_url: str) -> RawJob:
                return await self._source.get_job(job_url)

            async def supports_application(self) -> bool:
                return await self._source.supports_application()

            async def close(self) -> None:
                await self._source.close()

        widened = ZeroAuthSerpApi(inner)
        summary = await Harness(widened).run(
            limits=SearchLimits(discover=20, shortlist=25, overfetch_factor=2.0),
        )

        assert [call.limit for call in widened.search_calls] == [40]
        assert summary.raw == 40
        assert len(zero_auth_requests) > len(plain_requests)
        assert plain_limits == [20]


# ---------------------------------------------------------------------------
# No threshold moves
# ---------------------------------------------------------------------------


class TestNoThresholdMoves:
    async def test_a_widened_query_still_filters_a_low_paid_posting(self) -> None:
        good = _raw_job(index=1, salary_raw="EGP 40,000/month", currency_raw="EGP")
        cheap = _raw_job(index=2, company="Cheap", salary_raw="EGP 1,000/month", currency_raw="EGP")
        source = FakeSource(jobs=[good, cheap])
        harness = Harness(source, scorer=FakeScorer())

        summary = await harness.run(
            salary_floors={("EGP", "YEAR"): 300_000},
            limits=SearchLimits(discover=10, shortlist=25, overfetch_factor=2.0),
        )

        # The widening widened the fetch, never the floor.
        assert summary.discovered == 2
        assert summary.salary_rejected == 1
        assert summary.shortlisted == 1

    async def test_the_shortlist_cap_still_truncates_a_widened_cycle(self) -> None:
        jobs = [_raw_job(index=i, company=f"c{i}") for i in range(60)]
        source = FakeSource(jobs=jobs)
        harness = Harness(source, scorer=FakeScorer())

        summary = await harness.run(
            limits=SearchLimits(discover=10, shortlist=5, overfetch_factor=2.0),
        )

        # More arrived, and the cap held: the quota is per unique job, not
        # per request.
        assert summary.discovered == 60
        assert summary.shortlisted == 5

    async def test_the_overfetched_postings_are_scored_like_any_others(self) -> None:
        jobs = [_raw_job(index=i, company=f"c{i}") for i in range(30)]
        source = FakeSource(jobs=jobs)
        scorer = FakeScorer()
        harness = Harness(source, scorer=scorer)

        summary = await harness.run(
            limits=SearchLimits(discover=10, shortlist=25, overfetch_factor=2.0),
        )

        assert summary.scored == 25
        assert len(scorer.calls) == 25


# ---------------------------------------------------------------------------
# The run row
# ---------------------------------------------------------------------------


class TestRunRow:
    async def test_the_row_records_the_query_provenance(self) -> None:
        source = FakeSource(jobs=[_raw_job(index=i, company=f"c{i}") for i in range(4)])
        harness = Harness(source)

        await harness.run(limits=SearchLimits(discover=10, shortlist=25, overfetch_factor=2.0))

        row = harness.run_store.inserted[0]
        assert row["jobs_fetched_raw"] == 4
        assert row["jobs_unique_live"] == 4
        assert row[DISCOVER_DEFICIT] == 6

    async def test_a_short_cycle_records_the_deficit_it_left(self) -> None:
        source = FakeSource(jobs=[_raw_job(index=1)])
        harness = Harness(source)

        summary = await harness.run(
            limits=SearchLimits(discover=50, shortlist=25, overfetch_factor=2.0),
        )

        assert summary.discover_cap == 50
        assert summary.discover_deficit == 49

    async def test_a_full_cycle_records_no_deficit(self) -> None:
        jobs = [_raw_job(index=i, company=f"c{i}") for i in range(60)]
        source = FakeSource(jobs=jobs)
        harness = Harness(source)

        await harness.run(limits=SearchLimits(discover=10, shortlist=25, overfetch_factor=2.0))

        assert harness.run_store.inserted[0][DISCOVER_DEFICIT] == 0

    async def test_dead_postings_count_against_the_quota(self) -> None:
        # A posting the liveness probe reports closed is one the fetch
        # paid for and the candidate did not get, so it lands in the
        # deficit rather than being quietly forgotten.
        class OneDeadProbe:
            name = "probe"

            async def is_live(self, job_url: str) -> bool:
                return True

            async def is_live_batch(self, job_urls: list[str]) -> dict[str, bool]:
                return {url: index > 0 for index, url in enumerate(job_urls)}

        live = [_raw_job(index=i, company=f"c{i}") for i in range(1, 4)]
        source = FakeSource(jobs=[_raw_job(index=0), *live])
        harness = Harness(source, liveness=OneDeadProbe())

        summary = await harness.run(
            limits=SearchLimits(discover=10, shortlist=25, overfetch_factor=1.0),
        )

        assert summary.liveness_dropped == 1
        assert summary.unique_live == 3
        assert summary.discover_deficit == 7
        row = harness.run_store.inserted[0]
        assert row["jobs_unique_live"] == 3
        assert row[DISCOVER_DEFICIT] == 7


# ---------------------------------------------------------------------------
# Rollover
# ---------------------------------------------------------------------------


class TestRollover:
    async def test_a_previous_deficit_widens_the_next_cycle(self) -> None:
        carry = RecordingCarry(deficit=20)
        source = FakeSource(jobs=[_raw_job(index=1)])
        harness = Harness(source, carry=carry)

        summary = await harness.run(
            limits=SearchLimits(discover=50, shortlist=25, overfetch_factor=1.4),
        )

        assert summary.discover_cap == 70
        assert [call.limit for call in source.search_calls] == [98]
        assert carry.reads == 1

    async def test_a_deficit_never_widens_past_max_discover(self) -> None:
        carry = RecordingCarry(deficit=500)
        source = FakeSource(jobs=[_raw_job(index=1)])
        harness = Harness(source, carry=carry)

        summary = await harness.run(
            limits=SearchLimits(discover=MAX_DISCOVER, overfetch_factor=2.0),
        )

        assert summary.discover_cap == MAX_DISCOVER
        assert [call.limit for call in source.search_calls] == [MAX_DISCOVER]

    async def test_no_carry_store_means_no_rollover(self) -> None:
        source = FakeSource(jobs=[_raw_job(index=1)])
        harness = Harness(source)

        summary = await harness.run(limits=SearchLimits(discover=50, overfetch_factor=1.4))

        assert summary.discover_cap == 50
        assert [call.limit for call in source.search_calls] == [70]

    async def test_no_previous_run_means_no_rollover(self) -> None:
        carry = RecordingCarry(deficit=None)
        source = FakeSource(jobs=[_raw_job(index=1)])
        harness = Harness(source, carry=carry)

        summary = await harness.run(limits=SearchLimits(discover=50, overfetch_factor=1.4))

        assert summary.discover_cap == 50
        assert carry.reads == 1

    async def test_the_deficit_is_recomputed_not_accumulated(self) -> None:
        # One cycle leaves 20 unspent; the next spends 70 and fills it.
        # The second row carries its own shortfall, never the two added
        # together.
        jobs = [_raw_job(index=i, company=f"c{i}") for i in range(70)]
        carry = RecordingCarry(deficit=20)
        source = FakeSource(jobs=jobs)
        harness = Harness(source, carry=carry)

        await harness.run(
            run_key="run-1",
            limits=SearchLimits(discover=50, shortlist=25, overfetch_factor=1.0),
        )
        second = await harness.run(
            run_key="run-2",
            limits=SearchLimits(discover=50, shortlist=25, overfetch_factor=1.0),
        )

        assert second.discover_cap == 70
        assert second.unique_live == 70
        assert second.discover_deficit == 0

    async def test_a_carry_from_a_full_cycle_rolls_forward_as_nothing(self) -> None:
        carry = RecordingCarry(deficit=0)
        source = FakeSource(jobs=[_raw_job(index=1)])
        harness = Harness(source, carry=carry)

        summary = await harness.run(limits=SearchLimits(discover=50, overfetch_factor=1.4))

        assert summary.discover_cap == 50


# ---------------------------------------------------------------------------
# Idempotent replay
# ---------------------------------------------------------------------------


class TestReplay:
    async def test_a_replayed_run_spends_and_writes_no_carry(self) -> None:
        source = FakeSource(jobs=[_raw_job(index=1)])
        carry = RecordingCarry(deficit=None)
        harness = Harness(source, carry=carry)

        first = await harness.run(limits=SearchLimits(discover=50, overfetch_factor=1.4))
        assert first.discover_deficit == 49
        assert first.discover_cap == 50
        assert source.search_calls[0].limit == 70

        # The previous cycle's carry is now available. A replay of the
        # same run_key must read the recorded row and change nothing.
        carry.deficit = 49
        second = await harness.run(limits=SearchLimits(discover=50, overfetch_factor=1.4))

        assert second.replayed is True
        assert second.discover_deficit == 49
        assert second.discover_cap == 0
        # No second widening, no second carry read, no second row, no
        # re-emitted events.
        assert len(source.search_calls) == 1
        assert carry.reads == 1
        assert len(harness.run_store.inserted) == 1

    async def test_a_replay_reports_the_recorded_deficit_without_applying_it(self) -> None:
        source = FakeSource(jobs=[_raw_job(index=i, company=f"c{i}") for i in range(4)])
        harness = Harness(source)
        first = await harness.run(
            run_key="run-1",
            limits=SearchLimits(discover=10, shortlist=25, overfetch_factor=1.0),
        )
        assert first.discover_deficit == 6

        replay = await harness.run(
            run_key="run-1",
            limits=SearchLimits(discover=10, shortlist=25, overfetch_factor=1.0),
        )

        assert replay.replayed is True
        assert replay.unique_live == 4
        assert replay.discover_deficit == 6
        assert len(source.search_calls) == 1
        assert len(harness.run_store.inserted) == 1

    async def test_the_replay_gate_runs_before_the_carry_is_read(self) -> None:
        carry = RecordingCarry(deficit=30)
        source = FakeSource(jobs=[_raw_job(index=1)])
        harness = Harness(source, carry=carry)
        await harness.run(limits=SearchLimits(discover=50, overfetch_factor=1.0))

        reads_before = carry.reads
        replayed = await harness.run(limits=SearchLimits(discover=50, overfetch_factor=1.0))

        assert replayed.replayed is True
        # No widening was applied a second time.
        assert carry.reads == reads_before
        assert len(source.search_calls) == 1
