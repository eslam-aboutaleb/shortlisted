"""The discovery pipeline (spec §14).

Fake sources feed the pipeline end to end: a thousand
postings collapse onto the shortlist cap, every stage
emits its event, and a re-run with the same `run_key`
replays the recorded outcome instead of searching
again. `max_applications` bounds the applications a
later cycle may prepare — never the jobs discovered
(spec §69).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.application.job.discovery import (
    DEFAULT_RETRY_BASE_SECONDS,
    DEFAULT_RETRY_MAX_SECONDS,
    DEFAULT_SOURCE_ATTEMPTS,
    SOURCE_SKIPPED,
    DiscoverJobsUseCase,
    DiscoverySummary,
    normalize_raw_job,
)
from app.domain.common.clock import FrozenClock, SequentialGenerator
from app.domain.common.errors import (
    BlockedError,
    PermanentError,
    TransientError,
    UnknownError,
)
from app.domain.common.ids import CandidateId, JobId
from app.domain.common.money import SalaryPeriod
from app.domain.common.text_norm import Seniority
from app.domain.job.company import company_key
from app.domain.job.events import (
    DUPLICATE_FINGERPRINT,
    JOB_DISCOVERED,
    JOB_FILTERED,
    JOB_SCORED,
    STAGE_DEDUP,
    STAGE_HARD_FILTERS,
    STAGE_SALARY,
    ScoreOutcome,
)
from app.domain.job.fingerprint import JobFingerprint
from app.domain.job.job import (
    EmploymentType as JobEmploymentType,
)
from app.domain.job.job import (
    Job,
    RemoteType,
)
from app.domain.job.salary import SalaryState
from app.domain.job_search.preferences import (
    SearchLimits,
    SearchPreferences,
)
from app.domain.job_search.sponsorship import SponsorshipPolicy
from app.domain.ports import (
    ComplianceDecision,
    ComplianceVerdict,
    DomainEvent,
    FXRate,
    JobQuery,
    JobRecord,
    RawJob,
)
from app.infrastructure.db.mappers.job import job_to_record
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.repositories.in_memory.job_store import InMemoryJobStore

pytestmark = pytest.mark.unit

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
CANDIDATE = CandidateId("candidate-1")
RUN_KEY = "run-2026-01-15"


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeSource:
    """A job source returning a fixed payload."""

    name = "fake"

    def __init__(
        self,
        jobs: list[RawJob] | None = None,
        *,
        configured: bool = True,
    ) -> None:
        self._jobs = jobs or []
        self._configured = configured
        self.search_calls: list[JobQuery] = []

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return self._configured

    async def search(self, query: JobQuery) -> list[RawJob]:
        self.search_calls.append(query)
        return list(self._jobs)

    async def get_job(self, job_url: str) -> RawJob:
        raise AssertionError("get_job is not part of the discovery path")

    async def supports_application(self) -> bool:
        return False

    async def close(self) -> None:
        return None


class BlockedSource(FakeSource):
    """A source that refuses every search (a compliance refusal)."""

    async def search(self, query: JobQuery) -> list[RawJob]:
        raise BlockedError("source refused the search", rule="source_allow_list")


class FailingSource(FakeSource):
    """A source that raises the same classified error on every search."""

    def __init__(self, error: Exception, name: str = "failing") -> None:
        super().__init__()
        self._error = error
        self.name = name

    async def search(self, query: JobQuery) -> list[RawJob]:
        self.search_calls.append(query)
        raise self._error


class TransientSource(FakeSource):
    """A source that fails transiently, then recovers.

    `failures` is how many calls raise: a source that never
    recovers is one with `failures` above the retry budget.
    """

    def __init__(self, jobs: list[RawJob] | None = None, *, failures: int = 99) -> None:
        super().__init__(jobs)
        self._failures = failures
        self.name = "transient"

    async def search(self, query: JobQuery) -> list[RawJob]:
        self.search_calls.append(query)
        if len(self.search_calls) <= self._failures:
            raise TransientError("the upstream timed out")
        return list(self._jobs)


class RecordingSleeper:
    """The injected sleeper: records the backoff, never waits."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


class PinnedRandom:
    """A `RandomSource` pinned to one value, so jitter is reproducible."""

    def __init__(self, value: float = 1.0) -> None:
        self._value = value

    def random(self) -> float:
        return self._value

    def randint(self, low: int, high: int) -> int:
        return low


class FakeEventBus:
    """An event bus recording every published event."""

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

    def by_name(self, name: str) -> list[DomainEvent]:
        return [event for event in self.events if event.name == name]


class FakeSearchRunStore:
    """`search_runs` persistence with the real uniqueness rule."""

    def __init__(self) -> None:
        self.runs: dict[tuple[str, str], dict[str, Any]] = {}
        self.inserted: list[dict[str, Any]] = []

    async def find_run(
        self, *, candidate_id: CandidateId, run_key: str
    ) -> Mapping[str, Any] | None:
        return self.runs.get((str(candidate_id), run_key))

    async def insert_run(self, *, run: Mapping[str, Any]) -> None:
        key = (str(run["candidate_id"]), str(run["run_key"]))
        if key in self.runs:
            raise PermanentError("a search_runs row already exists for this run_key")
        self.runs[key] = dict(run)
        self.inserted.append(dict(run))


class FakeSearchMatrixStore:
    """`search_matrix_entries` persistence, replaced per run."""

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
    """Discovered-postings persistence."""

    def __init__(self) -> None:
        self.saved: list[tuple[str, list[Job], datetime]] = []

    async def save_discovered(
        self,
        *,
        candidate_id: CandidateId,
        jobs: Sequence[Job],
        discovered_at: datetime,
    ) -> list[JobRecord]:
        self.saved.append((str(candidate_id), list(jobs), discovered_at))
        return [
            job_to_record(job, candidate_id=candidate_id, discovered_at=discovered_at)
            for job in jobs
        ]


class FakeScorer:
    """The scoring hook used to pin discovery, returning one fixed score."""

    def __init__(self, score: int = 80) -> None:
        self.fixed_score = score
        self.calls: list[Job] = []

    async def score(self, job: Job, *, preferences: SearchPreferences) -> ScoreOutcome:
        self.calls.append(job)
        return ScoreOutcome(score=self.fixed_score)


class FakeMatchStore:
    """`job_matches` persistence, recording what was written."""

    def __init__(self) -> None:
        self.records: list[Any] = []

    async def upsert(self, record: Any) -> Any:
        self.records.append(record)
        return record


#: The `FitScore` projection a scoring hook reports, small enough to read
#: and complete enough for the ranking store to accept.
SCRIPTED_FIT: dict[str, Any] = {
    "fit_score": 72,
    "confidence": 0.8,
    "strengths": ("python",),
    "gaps": (),
    "hard_failures": (),
    "required_match": 0.75,
    "preferred_match": 0.5,
    "explanations": ("scripted analysis",),
    "evidence_fact_ids": (),
    "dimension_scores": (),
}


class FakeFXRateProvider:
    """An FX provider returning one fixed rate of a given age."""

    name = "fake-fx"

    def __init__(self, *, rate: Decimal = Decimal("48"), age_days: float = 0) -> None:
        self._rate = rate
        self._rate_timestamp = NOW - timedelta(days=age_days)

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return True

    async def get_rate(self, base: str, quote: str) -> FXRate | None:
        return FXRate(
            base=base,
            quote=quote,
            rate=self._rate,
            rate_timestamp=self._rate_timestamp,
            source=self.name,
            fetched_at=NOW,
        )

    async def supports(self, base: str, quote: str) -> bool:
        return True


class FakeCompliancePolicy:
    """A compliance policy with one fixed verdict."""

    def __init__(self, verdict: ComplianceVerdict = ComplianceVerdict.ALLOWED) -> None:
        self._verdict = verdict
        self.checked: list[str] = []

    async def check(self, host: str, *, purpose: str) -> ComplianceDecision:
        self.checked.append(host)
        return ComplianceDecision(host=host, verdict=self._verdict, reason="test")

    async def record_override(self, host: str, *, reason: str, actor: str) -> str:
        return "override-1"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _raw_job(
    *,
    index: int = 0,
    title: str = "Senior AI Engineer",
    company: str = "Acme",
    url: str | None = None,
    external_id: str | None = None,
    location_raw: str | None = "Cairo, Egypt",
    remote: bool | None = None,
    salary_raw: str | None = None,
    currency_raw: str | None = None,
    posted_at: datetime | None = None,
    employment_type: str | None = "FULL_TIME",
    seniority_raw: str | None = None,
    tags: tuple[str, ...] = (),
    description_html: str = "<p>Build the AI platform.</p>",
) -> RawJob:
    return RawJob(
        source="fake",
        external_id=external_id or f"ext-{index}",
        url=url or f"https://example.com/jobs/{index}",
        title=title,
        description_html=description_html,
        company_raw=company,
        location_raw=location_raw,
        remote=remote,
        salary_raw=salary_raw,
        currency_raw=currency_raw,
        posted_at=posted_at if posted_at is not None else NOW - timedelta(days=1),
        employment_type=employment_type,
        seniority_raw=seniority_raw,
        tags=tags,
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

    async def run(self, **preferences: Any) -> DiscoverySummary:
        return await self.use_case.execute(
            candidate_id=CANDIDATE,
            preferences=_prefs(**preferences),
            run_key=RUN_KEY,
        )


# ---------------------------------------------------------------------------
# The funnel
# ---------------------------------------------------------------------------


async def test_a_thousand_postings_collapse_onto_the_shortlist_cap() -> None:
    source = FakeSource(jobs=[_raw_job(index=i, company=f"c{i}") for i in range(1000)])
    harness = Harness(source, scorer=FakeScorer())

    summary = await harness.run()

    assert summary.raw == 1000
    assert summary.discovered == 1000
    assert summary.duplicates == 0
    assert summary.salary_rejected == 0
    assert summary.filtered == 0
    assert summary.shortlisted == 25
    assert len(summary.shortlist) == 25
    assert summary.scored == 25
    assert len(harness.bus.by_name(JOB_DISCOVERED)) == 1000
    assert len(harness.bus.by_name(JOB_SCORED)) == 25


async def test_max_applications_bounds_applications_not_discovery() -> None:
    source = FakeSource(jobs=[_raw_job(index=i, company=f"c{i}") for i in range(1000)])
    harness = Harness(source)

    summary = await harness.run(
        limits=SearchLimits(discover=500, shortlist=25, prepare=3, submit=2)
    )

    # `max_applications` (limits.prepare) bounds applications prepared
    # per cycle; discovery is bounded only by the shortlist cap.
    assert summary.discovered == 1000
    assert summary.shortlisted == 25
    assert len(summary.shortlist) == 25
    matrix = summary.matrix
    assert matrix is not None
    assert all(entry.max_applications == 3 for entry in matrix.entries)
    persisted = harness.matrix_store.replacements[0][2]
    assert all(entry["max_applications"] == 3 for entry in persisted)


async def test_every_stage_emits_its_event() -> None:
    survivor = _raw_job(index=1, salary_raw="EGP 30,000/month", currency_raw="EGP")
    duplicate = _raw_job(
        index=2,
        url="https://example.com/jobs/1",
        salary_raw="EGP 30,000/month",
        currency_raw="EGP",
    )
    stale = _raw_job(index=3, posted_at=NOW - timedelta(days=30))
    low_paid = _raw_job(index=4, salary_raw="EGP 1000/month", currency_raw="EGP")
    harness = Harness(
        FakeSource(jobs=[survivor, duplicate, stale, low_paid]),
        scorer=FakeScorer(),
    )

    summary = await harness.run(salary_floors={("EGP", "YEAR"): 300000})

    assert summary.raw == 4
    assert summary.discovered == 4
    assert summary.duplicates == 1
    assert summary.salary_rejected == 1
    assert summary.filtered == 1
    assert summary.shortlisted == 1

    discovered = harness.bus.by_name(JOB_DISCOVERED)
    assert len(discovered) == 4
    first = discovered[0]
    assert first.candidate_id == CANDIDATE
    assert first.occurred_at == NOW
    assert first.job_id == JobId("job-000001")
    assert first.payload["source"] == "fake"
    assert first.payload["title"] == "Senior AI Engineer"
    assert first.payload["company"] == "Acme"
    assert first.payload["fingerprint"]

    filtered = harness.bus.by_name(JOB_FILTERED)
    by_stage = {event.payload["stage"]: event for event in filtered}
    assert set(by_stage) == {STAGE_DEDUP, STAGE_SALARY, STAGE_HARD_FILTERS}
    assert by_stage[STAGE_DEDUP].payload["job_id"] == "job-000002"
    assert by_stage[STAGE_DEDUP].payload["reasons"] == (DUPLICATE_FINGERPRINT,)
    assert by_stage[STAGE_SALARY].payload["job_id"] == "job-000004"
    assert by_stage[STAGE_SALARY].payload["reasons"] == ("below_minimum",)
    assert by_stage[STAGE_HARD_FILTERS].payload["job_id"] == "job-000003"
    assert by_stage[STAGE_HARD_FILTERS].payload["reasons"] == ("stale_posting",)

    scored = harness.bus.by_name(JOB_SCORED)
    assert len(scored) == 1
    assert scored[0].payload["job_id"] == "job-000001"
    assert scored[0].payload["score"] == 80


async def test_the_trace_id_threads_through_every_event() -> None:
    source = FakeSource(jobs=[_raw_job(index=1)])
    harness = Harness(source, scorer=FakeScorer())

    await harness.use_case.execute(
        candidate_id=CANDIDATE,
        preferences=_prefs(),
        run_key=RUN_KEY,
        trace_id="trace-1",
    )

    assert harness.bus.events
    assert all(event.trace_id == "trace-1" for event in harness.bus.events)


async def test_a_re_run_with_the_same_run_key_replays_the_recorded_outcome() -> None:
    source = FakeSource(jobs=[_raw_job(index=1)])
    harness = Harness(source, scorer=FakeScorer())

    first = await harness.run()
    assert first.replayed is False
    assert len(source.search_calls) == 1
    assert len(harness.run_store.inserted) == 1
    events_after_first = len(harness.bus.events)

    second = await harness.run()

    assert second.replayed is True
    assert second.discovered == first.discovered
    assert second.shortlisted == first.shortlisted
    assert second.shortlist == ()
    assert second.matrix is None
    # No new searches, no duplicate row, no re-emitted events.
    assert len(source.search_calls) == 1
    assert len(harness.run_store.inserted) == 1
    assert len(harness.matrix_store.replacements) == 1
    assert len(harness.bus.events) == events_after_first


async def test_an_empty_run_key_is_rejected() -> None:
    harness = Harness(FakeSource(jobs=[_raw_job(index=1)]))

    with pytest.raises(PermanentError):
        await harness.use_case.execute(
            candidate_id=CANDIDATE,
            preferences=_prefs(),
            run_key="   ",
        )


# ---------------------------------------------------------------------------
# Stages
# ---------------------------------------------------------------------------


async def test_exact_duplicates_are_dropped_with_their_fingerprint() -> None:
    first = _raw_job(index=1)
    again = _raw_job(index=2, url="https://example.com/jobs/1")
    harness = Harness(FakeSource(jobs=[first, again]))

    summary = await harness.run()

    assert summary.duplicates == 1
    assert summary.discovered == 2
    assert summary.shortlisted == 1
    events = harness.bus.by_name(JOB_FILTERED)
    assert len(events) == 1
    assert events[0].payload["stage"] == STAGE_DEDUP
    assert events[0].payload["reasons"] == (DUPLICATE_FINGERPRINT,)
    assert events[0].payload["fingerprint"] == JobFingerprint.compute(
        company="Acme",
        title="Senior AI Engineer",
        url="https://example.com/jobs/1",
        location="Cairo, Egypt",
        external_id="ext-1",
        posted_at=NOW - timedelta(days=1),
    )


async def test_fuzzy_duplicates_are_flagged_and_kept() -> None:
    first = _raw_job(index=1, title="Senior AI Engineer")
    near = _raw_job(index=2, title="Senior AI Software Engineer")
    harness = Harness(FakeSource(jobs=[first, near]))

    summary = await harness.run()

    assert summary.duplicates == 0
    assert summary.fuzzy_candidates == 1
    assert summary.discovered == 2
    assert summary.shortlisted == 2
    assert harness.bus.by_name(JOB_FILTERED) == []


async def test_a_below_floor_salary_is_rejected_at_the_salary_stage() -> None:
    low = _raw_job(index=1, salary_raw="EGP 1000/month", currency_raw="EGP")
    high = _raw_job(index=2, salary_raw="EGP 30,000/month", currency_raw="EGP")
    harness = Harness(FakeSource(jobs=[low, high]))

    summary = await harness.run(salary_floors={("EGP", "YEAR"): 300000})

    assert summary.salary_rejected == 1
    assert summary.shortlisted == 1
    events = harness.bus.by_name(JOB_FILTERED)
    assert len(events) == 1
    assert events[0].payload["stage"] == STAGE_SALARY
    assert events[0].payload["reasons"] == ("below_minimum",)


async def test_a_floor_that_could_not_be_checked_is_counted_not_silently_passed() -> None:
    """An unenforceable cross-currency floor must be visible, not invisible.

    The posting is KEPT: dropping it because a rate was unavailable would be
    worse than keeping it. But the candidate set a floor they care about and
    this posting was never compared against it, so the run has to say so. An
    earlier version kept the posting and reported nothing, which made an
    unwired process silently fail to enforce the floor.
    """
    usd = _raw_job(index=1, salary_raw="USD 2000/month", currency_raw="USD")

    # The provider refuses to quote, so the EGP floor cannot be evaluated.
    class UnavailableFXRateProvider:
        name = "unavailable"
        requires_credentials = False

        async def get_rate(self, base: str, quote: str) -> None:
            del base, quote
            return None

    harness = Harness(FakeSource(jobs=[usd]), fx_provider=UnavailableFXRateProvider())
    summary = await harness.run(salary_floors={("EGP", "YEAR"): 300000})

    assert summary.shortlisted == 1, "the posting must be kept, not dropped"
    assert summary.salary_rejected == 0, "keeping it is not a rejection"
    assert summary.salary_unverified == 1, "but the floor was never checked"
    # A same-currency floor needs no rate, so it must NOT be counted.
    same_currency = Harness(FakeSource(jobs=[usd]))
    assert (await same_currency.run(salary_floors={("USD", "YEAR"): 1})).salary_unverified == 0


async def test_an_undisclosed_salary_is_rejected_when_disclosure_is_required() -> None:
    secret = _raw_job(index=1)
    harness = Harness(FakeSource(jobs=[secret]))

    summary = await harness.run(require_disclosed_salary=True)

    assert summary.salary_rejected == 1
    assert summary.shortlisted == 0
    events = harness.bus.by_name(JOB_FILTERED)
    assert events[0].payload["stage"] == STAGE_SALARY
    assert events[0].payload["reasons"] == ("salary_not_disclosed",)


async def test_a_stale_fx_rate_is_flagged_never_silently_converted() -> None:
    # USD 100/month annualizes to 1,200 USD; at a fresh 48 EGP/USD that
    # is 57,600 EGP, below the 300,000 EGP floor. A fresh rate therefore
    # rejects the posting, while a stale rate must flag the verdict STALE
    # and let the posting through rather than guess a conversion.
    fresh = Harness(
        FakeSource(jobs=[_raw_job(index=1, salary_raw="USD 100/month", currency_raw="USD")]),
        fx_provider=FakeFXRateProvider(age_days=0),
    )
    stale = Harness(
        FakeSource(jobs=[_raw_job(index=1, salary_raw="USD 100/month", currency_raw="USD")]),
        fx_provider=FakeFXRateProvider(age_days=30),
    )

    fresh_summary = await fresh.run(salary_floors={("EGP", "YEAR"): 300000})
    stale_summary = await stale.run(salary_floors={("EGP", "YEAR"): 300000})

    assert fresh_summary.salary_rejected == 1
    assert stale_summary.salary_rejected == 0
    assert stale_summary.shortlisted == 1


async def test_a_stale_posting_is_rejected_by_the_hard_filters() -> None:
    stale = _raw_job(index=1, posted_at=NOW - timedelta(days=30))
    fresh = _raw_job(index=2)
    harness = Harness(FakeSource(jobs=[stale, fresh]))

    summary = await harness.run()

    assert summary.filtered == 1
    assert summary.shortlisted == 1
    events = harness.bus.by_name(JOB_FILTERED)
    assert len(events) == 1
    assert events[0].payload["stage"] == STAGE_HARD_FILTERS
    assert events[0].payload["reasons"] == ("stale_posting",)


async def test_the_scoring_hook_scores_the_shortlist() -> None:
    source = FakeSource(jobs=[_raw_job(index=i) for i in range(3)])
    scorer = FakeScorer(score=42)
    harness = Harness(source, scorer=scorer)

    summary = await harness.run()

    assert summary.scored == 3
    assert scorer.calls == list(summary.shortlist)
    events = harness.bus.by_name(JOB_SCORED)
    assert len(events) == 3
    assert all(event.payload["score"] == 42 for event in events)


async def test_without_a_scorer_no_scoring_happens() -> None:
    source = FakeSource(jobs=[_raw_job(index=1)])
    harness = Harness(source)

    summary = await harness.run()

    assert summary.scored == 0
    assert harness.bus.by_name(JOB_SCORED) == []


async def test_one_refused_posting_costs_only_itself() -> None:
    """A posting the scorer refuses must not discard the cycle's work."""

    class RefusingOne(FakeScorer):
        async def score(self, job: Job, *, preferences: SearchPreferences) -> ScoreOutcome:
            if job.source_job_id == "ext-0":
                raise PermanentError("the model refused this posting")
            return await super().score(job, preferences=preferences)

    source = FakeSource(jobs=[_raw_job(index=i) for i in range(3)])
    harness = Harness(source, scorer=RefusingOne(score=42))

    summary = await harness.run()

    # The cycle kept its work: every posting was scored, the refused one
    # carrying a zero with no rubric rather than failing the run.
    assert summary.scored == 3
    events = harness.bus.by_name(JOB_SCORED)
    assert len(events) == 3
    refused = [event for event in events if event.payload["score"] == 0]
    assert len(refused) == 1
    assert refused[0].payload.get("dimension_scores") is None
    scored = [event for event in events if event.payload["score"] == 42]
    assert len(scored) == 2


async def test_a_scorer_that_refuses_everything_fails_the_cycle() -> None:
    """Every posting refused is a systemic failure, not one bad posting."""

    class RefusingAll(FakeScorer):
        async def score(self, job: Job, *, preferences: SearchPreferences) -> ScoreOutcome:
            raise PermanentError("the model is unavailable")

    source = FakeSource(jobs=[_raw_job(index=i) for i in range(3)])
    harness = Harness(source, scorer=RefusingAll())

    with pytest.raises(PermanentError):
        await harness.run()


async def test_a_wired_match_store_receives_the_analyses() -> None:
    """The analysis lands where the pages read it, or it lands nowhere.

    `job_matches` is the only read path for a fit analysis: without the
    store wired, a cycle pays for the model call, publishes the event, and
    leaves the Jobs page reporting "not scored yet" for ever.
    """

    class AnalysingScorer(FakeScorer):
        async def score(self, job: Job, *, preferences: SearchPreferences) -> ScoreOutcome:
            outcome = await super().score(job, preferences=preferences)
            return ScoreOutcome(score=outcome.score, details=dict(SCRIPTED_FIT))

    source = FakeSource(jobs=[_raw_job(index=i) for i in range(2)])
    store = FakeMatchStore()
    harness = Harness(source, scorer=AnalysingScorer(), match_store=store)

    summary = await harness.run()

    assert summary.scored == 2
    assert len(store.records) == 2
    # The stored score is the analysis's own, not the projection's: the
    # ranker persists what the hook actually reported.
    assert {record.score for record in store.records} == {SCRIPTED_FIT["fit_score"]}


async def test_a_rediscovered_posting_is_analysed_under_its_stored_id() -> None:
    """A re-seen posting is analysed under the id it was first stored with.

    `(candidate_id, fingerprint)` is the dedup authority, so the second
    cycle updates the row the first one wrote rather than inserting a
    new one. Ranking under the ids this cycle minted would leave the
    stored analysis keyed by a job row that does not exist and write a
    second analysis beside it — and while the primary key was being
    rewritten on the way in, it refused the write and took the whole
    cycle with it.
    """

    class AnalysingScorer(FakeScorer):
        async def score(self, job: Job, *, preferences: SearchPreferences) -> ScoreOutcome:
            outcome = await super().score(job, preferences=preferences)
            return ScoreOutcome(score=outcome.score, details=dict(SCRIPTED_FIT))

    session = MemorySession()
    source = FakeSource(jobs=[_raw_job(index=i) for i in range(2)])
    store = FakeMatchStore()
    harness = Harness(
        source,
        scorer=AnalysingScorer(),
        job_store=InMemoryJobStore(session),
        match_store=store,
    )

    first = await harness.use_case.execute(
        candidate_id=CANDIDATE, preferences=_prefs(), run_key="cycle-1"
    )
    await session.commit()
    stored_ids_after_first = {str(record.job_id) for record in store.records}

    second = await harness.use_case.execute(
        candidate_id=CANDIDATE, preferences=_prefs(), run_key="cycle-2"
    )
    await session.commit()

    assert first.scored == 2
    assert second.scored == 2
    # Two postings, two rows: the second cycle updated the pair the
    # first one wrote rather than adding a second pair.
    rows = session.committed_rows("jobs")
    assert len(rows) == 2
    # And every analysis is keyed by one of those two rows, under the
    # same ids in both cycles — so `job_matches`' unique constraint on
    # `job_id` replaces the analysis instead of orphaning the old one.
    assert {str(record.job_id) for record in store.records} == {row["id"] for row in rows}
    assert {str(record.job_id) for record in store.records} == stored_ids_after_first


async def test_without_a_match_store_the_analysis_stays_unstored() -> None:

    class AnalysingScorer(FakeScorer):
        async def score(self, job: Job, *, preferences: SearchPreferences) -> ScoreOutcome:
            return ScoreOutcome(score=80, details=dict(SCRIPTED_FIT))

    source = FakeSource(jobs=[_raw_job(index=i) for i in range(2)])
    harness = Harness(source, scorer=AnalysingScorer())

    summary = await harness.run()

    assert summary.scored == 2
    assert len(harness.bus.by_name(JOB_SCORED)) == 2


# ---------------------------------------------------------------------------
# Source gating
# ---------------------------------------------------------------------------


async def test_an_unconfigured_source_is_skipped() -> None:
    source = FakeSource(jobs=[_raw_job(index=1)], configured=False)
    harness = Harness(source)

    summary = await harness.run()

    assert summary.raw == 0
    assert summary.discovered == 0
    assert source.search_calls == []


async def test_a_disallowed_source_is_skipped() -> None:
    source = FakeSource(jobs=[_raw_job(index=1)])
    compliance = FakeCompliancePolicy(ComplianceVerdict.DISALLOWED)
    harness = Harness(source, compliance=compliance)

    summary = await harness.run()

    assert summary.raw == 0
    assert source.search_calls == []
    assert compliance.checked == ["fake"]


async def test_a_blocked_source_does_not_fail_the_run() -> None:
    blocked = BlockedSource()
    working = FakeSource(jobs=[_raw_job(index=1)])
    harness = Harness(blocked, working)

    summary = await harness.run()

    assert summary.raw == 1
    assert summary.discovered == 1
    assert summary.shortlisted == 1
    assert summary.sources_skipped == ("fake",)


async def test_a_transient_source_failure_is_retried_then_recovered() -> None:
    """A network blip costs a backoff, not the cycle.

    The retry is injected: the sleeper records the delays it was
    asked for instead of waiting, and the jitter source is pinned,
    so the backoff sequence is an assertion and not a sleep.
    """
    source = TransientSource(jobs=[_raw_job(index=1)], failures=1)
    sleeper = RecordingSleeper()
    harness = Harness(source, sleeper=sleeper, random_source=PinnedRandom(1.0))

    summary = await harness.run()

    assert summary.raw == 1
    assert summary.shortlisted == 1
    assert summary.sources_skipped == ()
    assert len(source.search_calls) == 2
    assert sleeper.delays == [DEFAULT_RETRY_BASE_SECONDS]


async def test_a_transient_source_that_never_recovers_is_skipped_not_fatal() -> None:
    """An unavailable source ends the cycle for itself, not for the run.

    The other sources still answer, the source is recorded as
    skipped on an event and in the summary, and the run row is
    still written.
    """
    transient = TransientSource(jobs=[], failures=99)
    working = FakeSource(jobs=[_raw_job(index=1)])
    sleeper = RecordingSleeper()
    harness = Harness(transient, working, sleeper=sleeper, random_source=PinnedRandom(1.0))

    summary = await harness.run()

    assert summary.raw == 1
    assert summary.discovered == 1
    assert summary.shortlisted == 1
    assert summary.sources_skipped == ("transient",)
    # Three attempts, so two backoffs: bounded, not a loop.
    assert len(transient.search_calls) == DEFAULT_SOURCE_ATTEMPTS
    assert sleeper.delays == [DEFAULT_RETRY_BASE_SECONDS, DEFAULT_RETRY_BASE_SECONDS * 2]

    skipped = [event for event in harness.bus.events if event.name == SOURCE_SKIPPED]
    assert len(skipped) == 1
    assert skipped[0].payload["source"] == "transient"
    assert skipped[0].payload["error"] == "transient"
    assert skipped[0].candidate_id == CANDIDATE
    assert skipped[0].trace_id is None


async def test_the_backoff_stops_doubling_at_the_ceiling() -> None:
    """A source that is down for minutes must not hold the cycle open."""
    source = TransientSource(jobs=[], failures=99)
    sleeper = RecordingSleeper()
    harness = Harness(
        source,
        sleeper=sleeper,
        source_attempts=7,
        random_source=PinnedRandom(1.0),
    )

    await harness.run()

    assert len(sleeper.delays) == 6
    assert sleeper.delays == [
        DEFAULT_RETRY_BASE_SECONDS,
        DEFAULT_RETRY_BASE_SECONDS * 2,
        DEFAULT_RETRY_BASE_SECONDS * 4,
        DEFAULT_RETRY_BASE_SECONDS * 8,
        DEFAULT_RETRY_MAX_SECONDS,
        DEFAULT_RETRY_MAX_SECONDS,
    ]


async def test_a_permanent_or_blocked_failure_skips_the_source_without_retrying() -> None:
    """The error taxonomy decides: these classes are never blind-retried."""
    for error in (
        PermanentError("the source rejected the request"),
        BlockedError("compliance refused the search", rule="egress_guard"),
    ):
        source = FailingSource(error)
        working = FakeSource(jobs=[_raw_job(index=1)])
        sleeper = RecordingSleeper()
        harness = Harness(source, working, sleeper=sleeper)

        summary = await harness.run()

        assert summary.raw == 1
        assert summary.shortlisted == 1
        assert summary.sources_skipped == ("failing",)
        assert len(source.search_calls) == 1
        assert sleeper.delays == []


async def test_an_unclassified_failure_is_retried_once_then_skipped() -> None:
    """The error policy for `UnknownError` is one retry, then surface.

    Surfaced here means recorded as a skipped source — the cycle
    contract is that one unavailable source never fails the run — and
    never a blind retry loop.
    """
    source = FailingSource(UnknownError("the source did something unexpected"))
    working = FakeSource(jobs=[_raw_job(index=1)])
    sleeper = RecordingSleeper()
    harness = Harness(source, working, sleeper=sleeper, random_source=PinnedRandom(1.0))

    summary = await harness.run()

    assert summary.raw == 1
    assert summary.shortlisted == 1
    assert len(source.search_calls) == 2
    assert sleeper.delays == [DEFAULT_RETRY_BASE_SECONDS]


async def test_the_retry_jitter_comes_from_the_injected_random_source() -> None:
    """Half-jitter: the delay is the ceiling scaled into [1/2, 1], so a
    fleet of workers does not retry in lockstep."""
    source = TransientSource(jobs=[], failures=99)
    sleeper = RecordingSleeper()
    harness = Harness(source, sleeper=sleeper, random_source=PinnedRandom(0.0))

    await harness.run()

    assert sleeper.delays == [DEFAULT_RETRY_BASE_SECONDS / 2, DEFAULT_RETRY_BASE_SECONDS]


async def test_the_default_random_source_is_the_system_one() -> None:
    """Production keeps its own jitter source: no `random` in domain code."""
    use_case = DiscoverJobsUseCase(
        sources=(),
        fx_provider=FakeFXRateProvider(),
        event_bus=FakeEventBus(),
        search_run_store=FakeSearchRunStore(),
        search_matrix_store=FakeSearchMatrixStore(),
        job_store=FakeJobStore(),
        clock=FrozenClock(start=NOW),
        id_generator=SequentialGenerator(prefix="job"),
    )
    assert type(use_case.random_source).__name__ == "SystemRandomSource"
    assert use_case.source_attempts == DEFAULT_SOURCE_ATTEMPTS


# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------


def test_normalization_maps_a_raw_posting_onto_the_job_entity() -> None:
    raw = _raw_job(
        index=7,
        title="Senior AI Engineer",
        company="Acme Inc.",
        location_raw="Cairo, Egypt",
        remote=True,
        salary_raw="EGP 20,000/month",
        currency_raw="EGP",
        description_html="<p>Build the <strong>AI</strong> platform.</p>",
        tags=("Python", "AI"),
    )

    job = normalize_raw_job(raw, id_generator=SequentialGenerator(prefix="job"))

    assert job.id == JobId("job-000001")
    assert job.source == "fake"
    assert job.source_job_id == "ext-7"
    assert job.title == "Senior AI Engineer"
    assert job.company == "Acme Inc."
    assert job.company_normalized == company_key("Acme Inc.")
    assert job.location == ("Cairo", "Egypt")
    assert job.remote_type is RemoteType.REMOTE
    assert job.employment_type is JobEmploymentType.FULL_TIME
    assert job.seniority is Seniority.SENIOR
    assert job.description == "Build the AI platform."
    assert job.skills == ("Python", "AI")
    assert job.salary is not None
    assert job.salary.state is SalaryState.SALARY_KNOWN
    assert job.salary.original.currency == "EGP"
    assert job.salary.original.period is SalaryPeriod.MONTH
    assert job.posted_at == NOW - timedelta(days=1)
    assert job.job_url == "https://example.com/jobs/7"
    assert job.apply_url == "https://example.com/jobs/7"
    assert job.raw_source_data == {"index": 7}
    assert job.fingerprint == JobFingerprint.compute(
        company="Acme Inc.",
        title="Senior AI Engineer",
        url="https://example.com/jobs/7",
        location="Cairo, Egypt",
        external_id="ext-7",
        posted_at=NOW - timedelta(days=1),
    )


def test_normalization_survives_a_posting_that_states_nothing() -> None:
    raw = _raw_job(
        index=1,
        title="Engineer",
        location_raw=None,
        remote=None,
        employment_type=None,
        seniority_raw=None,
        description_html="",
    )

    job = normalize_raw_job(raw, id_generator=SequentialGenerator(prefix="job"))

    assert job.location == ()
    assert job.remote_type is RemoteType.UNKNOWN
    assert job.employment_type is JobEmploymentType.UNKNOWN
    assert job.seniority is Seniority.UNKNOWN
    assert job.description == ""
    assert job.salary is None


def test_normalization_prefers_the_source_seniority_label() -> None:
    raw = _raw_job(index=1, title="Engineer", seniority_raw="STAFF")

    job = normalize_raw_job(raw, id_generator=SequentialGenerator(prefix="job"))

    assert job.seniority is Seniority.STAFF


def test_normalization_extracts_the_stated_requirements_from_the_description() -> None:
    """The deterministic requirement guard can only fire on requirements
    the pipeline populated.

    A posting that states its requirements in prose is the common case:
    the sentences that state a requirement are kept, split by polarity,
    so the cascade and the experience filter see "5+ years Python
    required" as a requirement and "Kubernetes preferred" as a
    preference.
    """
    raw = _raw_job(
        index=1,
        description_html=(
            "<p>Build the AI platform. 5+ years of Python required. Kubernetes preferred.</p>"
        ),
    )

    job = normalize_raw_job(raw, id_generator=SequentialGenerator(prefix="job"))

    assert job.requirements == ("5+ years of Python required",)
    assert job.preferred_requirements == ("Kubernetes preferred",)


def test_normalization_finds_an_experience_floor_without_a_polarity_word() -> None:
    raw = _raw_job(index=1, description_html="<p>Minimum 5 years of experience.</p>")

    job = normalize_raw_job(raw, id_generator=SequentialGenerator(prefix="job"))

    assert job.requirements == ("Minimum 5 years of experience",)


def test_normalization_leaves_prose_out_of_the_requirements() -> None:
    """A sentence about the role is not a requirement.

    Parsing every sentence would turn every verb in every posting into
    a required technology and veto good postings, which is exactly what
    the cascade's requirement text is documented not to do.
    """
    raw = _raw_job(
        index=1,
        description_html="<p>You will build the AI platform with Python.</p>",
    )

    job = normalize_raw_job(raw, id_generator=SequentialGenerator(prefix="job"))

    assert job.requirements == ()
    assert job.preferred_requirements == ()


def test_normalization_records_no_requirement_for_a_posting_that_states_none() -> None:
    """A listing that states nothing has no requirements, not a
    requirement of zero: downstream that is "nothing stated", which the
    experience filter keeps and the cascade does not veto."""
    raw = _raw_job(index=1, description_html="<p>Join us.</p>")

    job = normalize_raw_job(raw, id_generator=SequentialGenerator(prefix="job"))

    assert job.requirements == ()
    assert job.preferred_requirements == ()


def test_normalization_drops_a_requirement_the_posting_negates() -> None:
    """ "German is not required" is not a requirement.

    A clause that takes its own signal back names a skill the employer
    said it does *not* want, so listing it as a demand would veto a
    candidate over nothing. The real "Python required" clause survives.
    """
    raw = _raw_job(
        index=1,
        description_html=(
            "<p>German is not required. 5+ years of Python required. No degree needed.</p>"
        ),
    )

    job = normalize_raw_job(raw, id_generator=SequentialGenerator(prefix="job"))

    assert job.requirements == ("5+ years of Python required",)


def test_normalization_leaves_benefits_out_of_the_requirements() -> None:
    """A perk that names a requirement word is still a perk.

    "If needed, we can also provide you an ergonomic chair" describes
    what the company gives, not what it asks, so the stray "needed"
    must not turn it into a requirement. The genuine demand is kept.
    """
    raw = _raw_job(
        index=1,
        description_html=(
            "<p>If needed, we can also provide you with a chair. "
            "You can look forward to flexible hours. "
            "Kubernetes is required.</p>"
        ),
    )

    job = normalize_raw_job(raw, id_generator=SequentialGenerator(prefix="job"))

    assert job.requirements == ("Kubernetes is required",)


def test_normalization_keeps_a_real_requirement_that_mentions_no() -> None:
    """A "no" that never reaches a signal never negates the requirement.

    The negation match is bounded to the clause; here "no" frames the
    working style and the demand is stated plainly, so it survives.
    """
    raw = _raw_job(
        index=1,
        description_html="<p>You have no fixed desk. Python required.</p>",
    )

    job = normalize_raw_job(raw, id_generator=SequentialGenerator(prefix="job"))

    assert job.requirements == ("Python required",)


def test_the_negation_and_perk_guards_are_bounded_to_their_patterns() -> None:
    """The two new guards fire only on the phrasings they name.

    A direct assertion, so the regexes cannot quietly widen under a
    wording change: "X is not required" negates, "X required" does not,
    "we can provide" is a perk, "you will need" is a demand.
    """
    from app.application.job.discovery import _is_negated, _is_perk, _is_required

    assert _is_negated("german is not required") is True
    assert _is_negated("no degree needed") is True
    assert _is_negated("experience not necessary for juniors") is True
    assert _is_required("python required") is True

    assert _is_perk("if needed, we can also provide you with a chair") is True
    assert _is_perk("you can look forward to flexible hours") is True
    assert _is_required("you will need 5 years of experience") is True
    assert _is_negated("you will need 5 years of experience") is False
    assert _is_perk("python required") is False


def test_normalization_coerces_a_naive_posted_at_to_utc() -> None:
    """A JSON-LD `datePosted` arrives naive.

    Coerced here, so subtracting it from the clock's aware instant
    elsewhere never raises `TypeError`, and the fingerprint agrees with
    the one an aware source computes for the same instant.
    """
    yesterday = NOW - timedelta(days=1)
    naive = yesterday.replace(tzinfo=None)
    raw = _raw_job(index=1, posted_at=naive)

    job = normalize_raw_job(raw, id_generator=SequentialGenerator(prefix="job"))

    assert job.posted_at == yesterday
    assert job.posted_at is not None
    assert job.posted_at.tzinfo is not None


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------


async def test_the_matrix_is_persisted_for_inspection() -> None:
    harness = Harness(FakeSource(jobs=[]))

    summary = await harness.run()

    assert len(harness.matrix_store.replacements) == 1
    candidate_id, run_key, entries = harness.matrix_store.replacements[0]
    assert candidate_id == str(CANDIDATE)
    assert run_key == RUN_KEY
    assert entries
    assert entries[0]["role"] == "AI Engineer"
    assert entries[0]["keywords"] == ["AI Engineer"]
    assert summary.matrix is not None
    assert summary.matrix.entries[0].max_applications == 10


async def test_the_run_row_records_the_funnel() -> None:
    survivor = _raw_job(index=1, salary_raw="EGP 30,000/month", currency_raw="EGP")
    duplicate = _raw_job(index=2, url="https://example.com/jobs/1")
    stale = _raw_job(index=3, posted_at=NOW - timedelta(days=30))
    low_paid = _raw_job(index=4, salary_raw="EGP 1000/month", currency_raw="EGP")
    harness = Harness(FakeSource(jobs=[survivor, duplicate, stale, low_paid]))

    await harness.run(salary_floors={("EGP", "YEAR"): 300000})

    assert len(harness.run_store.inserted) == 1
    row = harness.run_store.inserted[0]
    assert row["candidate_id"] == str(CANDIDATE)
    assert row["run_key"] == RUN_KEY
    assert row["status"] == "COMPLETED"
    assert row["jobs_discovered"] == 4
    assert row["jobs_deduplicated"] == 1
    assert row["jobs_filtered_out"] == 2
    assert row["preferences_hash"]
    assert row["window_start"] == NOW - timedelta(days=7)
    assert row["window_end"] == NOW


async def test_shortlisted_postings_are_persisted_as_discovered() -> None:
    source = FakeSource(jobs=[_raw_job(index=1)])
    harness = Harness(source)

    summary = await harness.run()

    assert len(harness.job_store.saved) == 1
    candidate_id, jobs, discovered_at = harness.job_store.saved[0]
    assert candidate_id == str(CANDIDATE)
    assert jobs == list(summary.shortlist)
    assert discovered_at == NOW


async def test_every_surviving_posting_is_persisted_not_only_the_shortlist() -> None:
    """The candidate sees what the searchers returned, filtered and all.

    A posting that cleared the salary policy, hard filters and liveness
    probe is persisted even when it falls past the shortlist cap; the cap
    bounds only the scored budget, and scoring is pinned to it. Persisting
    just the cap would hide every real posting below it — a narrower view
    than the candidate asked for.
    """
    source = FakeSource(jobs=[_raw_job(index=i, company=f"c{i}") for i in range(30)])
    harness = Harness(source, scorer=FakeScorer())

    summary = await harness.run()

    assert summary.unique_live == 30
    assert summary.shortlisted == 25
    assert summary.scored == 25
    assert len(harness.job_store.saved) == 1
    _, jobs, _ = harness.job_store.saved[0]
    # Persisted in the survivors' own order, of which the shortlist is the
    # scored prefix; the nine past the cap are still here, just unscored.
    assert len(jobs) == 30
    assert jobs[:25] == list(summary.shortlist)


# ---------------------------------------------------------------------------
# The sponsorship tier histogram
# ---------------------------------------------------------------------------


def _sponsorship_job(*, index: int, text: str) -> RawJob:
    return _raw_job(
        index=index,
        company=f"sponsor-{index}",
        description_html=f"<p>{text}</p>",
    )


async def test_the_histogram_counts_every_posting_the_stage_read() -> None:
    """One posting per tier, all three counted, none filtered."""
    source = FakeSource(
        jobs=[
            _sponsorship_job(index=1, text="We offer visa sponsorship for this role."),
            _sponsorship_job(index=2, text="We do not sponsor visas."),
            _sponsorship_job(index=3, text="Build the AI platform."),
        ]
    )
    harness = Harness(source)

    summary = await harness.run()

    assert summary.sponsorship_tiers == {"offer": 1, "refusal": 1, "silence": 1}


async def test_a_filtered_refusal_is_still_counted() -> None:
    """The refusal is filtered out of the funnel and still counted."""
    source = FakeSource(
        jobs=[
            _sponsorship_job(index=1, text="We do not sponsor visas."),
            _sponsorship_job(index=2, text="We offer visa sponsorship."),
        ]
    )
    harness = Harness(source)

    summary = await harness.run(
        sponsorship_policy=SponsorshipPolicy.REQUIRE,
    )

    assert summary.sponsorship_tiers == {"offer": 1, "refusal": 1}
    assert summary.filtered == 1


async def test_a_disabled_stage_counts_nothing() -> None:
    source = FakeSource(jobs=[_sponsorship_job(index=1, text="We offer visa sponsorship.")])
    harness = Harness(source, sponsorship_signals_enabled=False)

    summary = await harness.run()

    assert summary.sponsorship_tiers == {}
