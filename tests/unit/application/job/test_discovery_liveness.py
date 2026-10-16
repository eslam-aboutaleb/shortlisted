"""The discovery pipeline's liveness stage.

A `LivenessProbe` is the last gate before the shortlist
cap: a posting it reports definitively closed is dropped
before the scorer ever sees it, so evaluation budget is
never spent on a dead posting. Fail-open is the rule and
it is load-bearing — a posting that cannot be confirmed
dead is kept, because losing a real posting is worse than
scoring a dead one.

The probe is a fake with a controllable `{url: bool}`
map, so each test pins exactly which postings are dead.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.application.job.discovery import DiscoverJobsUseCase, DiscoverySummary
from app.domain.common.clock import FrozenClock, SequentialGenerator
from app.domain.common.ids import CandidateId
from app.domain.job.events import (
    DEAD_POSTING,
    JOB_DISCOVERED,
    JOB_FILTERED,
    JOB_SCORED,
    STAGE_LIVENESS,
    ScoreOutcome,
)
from app.domain.job.job import Job
from app.domain.job_search.preferences import SearchLimits, SearchPreferences
from app.domain.ports import (
    DomainEvent,
    FXRate,
    JobQuery,
    JobRecord,
    RawJob,
)
from app.infrastructure.db.mappers.job import job_to_record

pytestmark = pytest.mark.unit

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
CANDIDATE = CandidateId("candidate-1")
RUN_KEY = "run-2026-01-15"


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeLivenessProbe:
    """A probe with a controllable `{url: bool}` answer map.

    `answers` maps a URL to its liveness; a URL absent from
    the map is live (the fail-open default). `error`, when
    set, is raised from `is_live_batch` instead of answering.
    """

    name = "fake-liveness"

    def __init__(
        self,
        answers: Mapping[str, bool] | None = None,
        *,
        error: Exception | None = None,
    ) -> None:
        self._answers = dict(answers or {})
        self._error = error
        self.calls: list[list[str]] = []

    async def is_live(self, job_url: str) -> bool:
        del job_url
        raise AssertionError("the pipeline probes in batches")

    async def is_live_batch(self, job_urls: list[str]) -> dict[str, bool]:
        self.calls.append(list(job_urls))
        if self._error is not None:
            raise self._error
        return {url: self._answers.get(url, True) for url in job_urls}


class FakeSource:
    """A job source returning a fixed payload."""

    name = "fake"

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
            raise AssertionError("a search_runs row already exists for this run_key")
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
    """The scoring hook, recording every posting it scored."""

    def __init__(self, score: int = 80) -> None:
        self.fixed_score = score
        self.calls: list[Job] = []

    async def score(self, job: Job, *, preferences: SearchPreferences) -> ScoreOutcome:
        self.calls.append(job)
        return ScoreOutcome(score=self.fixed_score)


class FakeFXRateProvider:
    """An FX provider returning one fixed rate."""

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


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _raw_job(
    *,
    index: int = 0,
    url: str | None = None,
    title: str = "Senior AI Engineer",
    company: str = "Acme",
    posted_at: datetime | None = None,
) -> RawJob:
    return RawJob(
        source="fake",
        external_id=f"ext-{index}",
        url=url if url is not None else f"https://example.com/jobs/{index}",
        title=title,
        description_html="<p>Build the AI platform.</p>",
        company_raw=company,
        location_raw="Cairo, Egypt",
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

    def __init__(self, *sources: FakeSource, **overrides: Any) -> None:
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
# The stage
# ---------------------------------------------------------------------------


async def test_without_a_probe_no_posting_is_probed_and_counts_are_unchanged() -> None:
    """`liveness=None` is the default: the pipeline behaves as before."""
    source = FakeSource(jobs=[_raw_job(index=1), _raw_job(index=2)])
    harness = Harness(source, scorer=FakeScorer())

    summary = await harness.run()

    assert summary.liveness_checked == 0
    assert summary.liveness_dropped == 0
    assert summary.raw == 2
    assert summary.discovered == 2
    assert summary.shortlisted == 2
    assert summary.scored == 2
    assert summary.filtered_out == 0
    assert harness.bus.by_name(JOB_FILTERED) == []
    assert len(harness.bus.by_name(JOB_SCORED)) == 2


async def test_a_dead_posting_is_dropped_before_scoring() -> None:
    """A definitively closed posting never reaches the scorer."""
    live = _raw_job(index=1, url="https://example.com/jobs/live")
    dead = _raw_job(index=2, url="https://example.com/jobs/dead")
    probe = FakeLivenessProbe({"https://example.com/jobs/dead": False})
    scorer = FakeScorer()
    harness = Harness(
        FakeSource(jobs=[live, dead]),
        scorer=scorer,
        liveness=probe,
    )

    summary = await harness.run()

    # Dropped from the shortlist, the store and the scorer.
    assert summary.shortlisted == 1
    assert list(summary.shortlist) == scorer.calls
    assert [job.job_url for job in summary.shortlist] == ["https://example.com/jobs/live"]
    assert len(harness.job_store.saved) == 1
    assert [job.job_url for job in harness.job_store.saved[0][1]] == [
        "https://example.com/jobs/live"
    ]
    # The counters agree: one posting probed, one dropped, one rejection.
    assert summary.liveness_checked == 2
    assert summary.liveness_dropped == 1
    assert summary.filtered_out == 1
    assert summary.filtered == 0
    assert summary.salary_rejected == 0
    # The run row records the drop as a filtered-out posting.
    assert harness.run_store.inserted[0]["jobs_filtered_out"] == 1
    assert harness.run_store.inserted[0]["jobs_shortlisted"] == 1
    # The drop is published like any other stage's rejection.
    filtered = harness.bus.by_name(JOB_FILTERED)
    assert len(filtered) == 1
    assert filtered[0].payload["stage"] == STAGE_LIVENESS
    assert filtered[0].payload["reasons"] == (DEAD_POSTING,)
    assert filtered[0].payload["job_id"] == "job-000002"
    assert filtered[0].candidate_id == CANDIDATE
    assert filtered[0].occurred_at == NOW
    # The survivor was scored exactly once.
    assert len(harness.bus.by_name(JOB_SCORED)) == 1


async def test_a_live_posting_proceeds_to_the_shortlist_and_scoring() -> None:
    live = _raw_job(index=1, url="https://example.com/jobs/live")
    probe = FakeLivenessProbe({"https://example.com/jobs/live": True})
    scorer = FakeScorer()
    harness = Harness(FakeSource(jobs=[live]), scorer=scorer, liveness=probe)

    summary = await harness.run()

    assert summary.liveness_checked == 1
    assert summary.liveness_dropped == 0
    assert summary.shortlisted == 1
    assert summary.scored == 1
    assert scorer.calls == list(summary.shortlist)
    assert harness.bus.by_name(JOB_FILTERED) == []


async def test_a_probe_failure_fails_open_and_keeps_every_posting() -> None:
    """A probe bug must never fail or shrink a discovery cycle."""
    first = _raw_job(index=1, url="https://example.com/jobs/1")
    second = _raw_job(index=2, url="https://example.com/jobs/2")
    probe = FakeLivenessProbe(error=RuntimeError("the probe exploded"))
    scorer = FakeScorer()
    harness = Harness(FakeSource(jobs=[first, second]), scorer=scorer, liveness=probe)

    summary = await harness.run()

    assert summary.shortlisted == 2
    assert summary.scored == 2
    assert summary.liveness_checked == 2
    assert summary.liveness_dropped == 0
    assert summary.filtered_out == 0
    assert harness.bus.by_name(JOB_FILTERED) == []
    assert len(harness.job_store.saved[0][1]) == 2


async def test_postings_without_a_url_are_never_probed_and_always_kept() -> None:
    """A posting with no URL has nothing to probe, so it stays."""
    no_url = _raw_job(index=1, url="")
    probe = FakeLivenessProbe()
    harness = Harness(FakeSource(jobs=[no_url]), scorer=FakeScorer(), liveness=probe)

    summary = await harness.run()

    assert probe.calls == []
    assert summary.liveness_checked == 0
    assert summary.liveness_dropped == 0
    assert summary.shortlisted == 1
    assert summary.scored == 1


async def test_liveness_checked_counts_only_postings_actually_probed() -> None:
    """Empty-URL postings reach the stage but are never probed."""
    no_url = _raw_job(index=1, url="")
    probed = _raw_job(index=2, url="https://example.com/jobs/2")
    probe = FakeLivenessProbe({"https://example.com/jobs/2": False})
    harness = Harness(
        FakeSource(jobs=[no_url, probed]),
        scorer=FakeScorer(),
        liveness=probe,
    )

    summary = await harness.run()

    assert probe.calls == [["https://example.com/jobs/2"]]
    assert summary.liveness_checked == 1
    assert summary.liveness_dropped == 1
    # The empty-URL posting survived; the probed one did not.
    assert [job.job_url for job in summary.shortlist] == [""]


async def test_only_postings_that_survived_the_hard_filters_are_probed() -> None:
    """The stage runs after the hard filters, so a rejected posting
    is never probed and never spends a probe request."""
    stale = _raw_job(index=1, posted_at=NOW - timedelta(days=30))
    fresh = _raw_job(index=2, url="https://example.com/jobs/fresh")
    probe = FakeLivenessProbe()
    harness = Harness(FakeSource(jobs=[stale, fresh]), liveness=probe)

    summary = await harness.run()

    assert probe.calls == [["https://example.com/jobs/fresh"]]
    assert summary.liveness_checked == 1
    assert summary.filtered == 1
    assert summary.filtered_out == 1
    assert summary.liveness_dropped == 0


async def test_the_liveness_event_carries_the_trace_id() -> None:
    dead = _raw_job(index=1, url="https://example.com/jobs/dead")
    probe = FakeLivenessProbe({"https://example.com/jobs/dead": False})
    harness = Harness(FakeSource(jobs=[dead]), liveness=probe)

    await harness.use_case.execute(
        candidate_id=CANDIDATE,
        preferences=_prefs(),
        run_key=RUN_KEY,
        trace_id="trace-1",
    )

    assert harness.bus.events
    assert all(event.trace_id == "trace-1" for event in harness.bus.events)


async def test_a_dead_posting_is_dropped_before_the_shortlist_cap() -> None:
    """The stage runs before the cap, so a dead posting never
    occupies a shortlist slot a live posting could have taken."""
    jobs = [_raw_job(index=i, url=f"https://example.com/jobs/{i}") for i in range(4)]
    # The first posting is dead; the cap is three, so the three
    # live postings must fill the shortlist without it.
    probe = FakeLivenessProbe({"https://example.com/jobs/0": False})
    harness = Harness(
        FakeSource(jobs=jobs),
        scorer=FakeScorer(),
        liveness=probe,
    )

    summary = await harness.run(limits=SearchLimits(discover=50, shortlist=3, prepare=10, submit=5))

    assert summary.liveness_dropped == 1
    assert summary.shortlisted == 3
    assert [job.job_url for job in summary.shortlist] == [
        "https://example.com/jobs/1",
        "https://example.com/jobs/2",
        "https://example.com/jobs/3",
    ]
    assert len(harness.bus.by_name(JOB_DISCOVERED)) == 4
