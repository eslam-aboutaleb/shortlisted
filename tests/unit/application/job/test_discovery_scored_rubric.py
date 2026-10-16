"""The discovery pipeline's `job.scored` payload.

The pipeline is one of two publishers of `job.scored` — the other is the
scoring task in `app.workers.scoring`, whose loop body is this cycle's.
`job_scored` now carries the five-dimension rubric, and both publishers
read it through the same helper (`app.application.job.discovery.reported_rubric`),
so what two things are pinned here:

* a hook that reports its whole analysis — the cascade does, through
  `ScoreOutcome.details`, which is `FitScore.to_dict()` — publishes the
  five dimensions with their tiers and scores on the event, in the
  bounded projection with no free text;
* a hook that reports nothing about them publishes exactly the payload
  this event has always carried, so a subscriber written against the old
  shape keeps working.

The last test goes further and drives the *other* publisher with the
same inputs, because the claim the two modules make is not "both carry a
rubric" but "a subscriber cannot tell which produced a score". One event
built by each, from the same job, outcome, clock and trace, must be the
same event.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.application.job.discovery import (
    DiscoverJobsUseCase,
    reported_rubric,
)
from app.domain.common.clock import FrozenClock, SequentialGenerator
from app.domain.common.ids import CandidateId
from app.domain.job.events import JOB_SCORED, ScoreOutcome
from app.domain.job.job import Job
from app.domain.job_search.preferences import SearchLimits, SearchPreferences
from app.domain.matching.fit_score import (
    EVIDENCE_PARTIAL,
    EVIDENCE_SUPPORTED,
    EVIDENCE_UNKNOWN,
    SCORING_DIMENSIONS,
    DimensionScore,
    FitScore,
)
from app.domain.ports import (
    ComplianceDecision,
    ComplianceVerdict,
    DomainEvent,
    FXRate,
    JobQuery,
    JobRecord,
    JobSource,
    RawJob,
)
from app.infrastructure.db.mappers.job import job_to_record

pytestmark = pytest.mark.unit

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
CANDIDATE = CandidateId("candidate-1")
RUN_KEY = "run-2026-01-15"
TRACE_ID = "trace-1"


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


def _raw_job(index: int = 0, company: str = "Acme") -> RawJob:
    return RawJob(
        source="fake",
        external_id=f"ext-{index}",
        url=f"https://example.com/jobs/{index}",
        title="Backend Engineer",
        description_html="<p>Build Python services.</p>",
        company_raw=company,
        location_raw="Cairo, Egypt",
        employment_type="FULL_TIME",
        seniority_raw="SENIOR",
        posted_at=NOW - timedelta(days=1),
        raw={"index": index},
    )


class FakeSource:
    """A job source returning a fixed payload."""

    name = "fake"

    def __init__(self, jobs: Sequence[RawJob]) -> None:
        self._jobs = list(jobs)

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return True

    async def search(self, query: JobQuery) -> list[RawJob]:
        del query
        return list(self._jobs)

    async def get_job(self, job_url: str) -> RawJob:
        del job_url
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

    def scored(self) -> list[DomainEvent]:
        return self.by_name(JOB_SCORED)


class FakeSearchRunStore:
    """`search_runs` persistence with the real uniqueness rule."""

    def __init__(self) -> None:
        self.runs: dict[tuple[str, str], dict[str, Any]] = {}

    async def find_run(
        self, *, candidate_id: CandidateId, run_key: str
    ) -> Mapping[str, Any] | None:
        return self.runs.get((str(candidate_id), run_key))

    async def find_last_run(self, *, candidate_id: CandidateId) -> Mapping[str, Any] | None:
        del candidate_id
        return None

    async def insert_run(self, *, run: Mapping[str, Any]) -> None:
        key = (str(run["candidate_id"]), str(run["run_key"]))
        self.runs[key] = dict(run)


class FakeSearchMatrixStore:
    async def replace_matrix(
        self,
        *,
        candidate_id: CandidateId,
        run_key: str,
        entries: Sequence[Mapping[str, Any]],
    ) -> None:
        del candidate_id, run_key, entries
        return None


class FakeJobStore:
    async def save_discovered(
        self,
        *,
        candidate_id: CandidateId,
        jobs: Sequence[Job],
        discovered_at: datetime,
    ) -> list[JobRecord]:
        return [
            job_to_record(job, candidate_id=candidate_id, discovered_at=discovered_at)
            for job in jobs
        ]


class FakeFXRateProvider:
    """An FX provider with one fixed rate, so the salary stage has an answer."""

    name = "fake-fx"

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return True

    async def get_rate(self, base: str, quote: str) -> FXRate | None:
        del base, quote
        return FXRate(
            base="USD",
            quote="EGP",
            rate=Decimal("48"),
            rate_timestamp=NOW,
            source=self.name,
            fetched_at=NOW,
        )

    async def supports(self, base: str, quote: str) -> bool:
        return True


class FakeCompliancePolicy:
    async def check(self, host: str, *, purpose: str) -> ComplianceDecision:
        del host, purpose
        return ComplianceDecision(
            host="example.com", verdict=ComplianceVerdict.ALLOWED, reason="test"
        )

    async def record_override(self, host: str, *, reason: str, actor: str) -> str:
        del host, reason, actor
        return "override-1"


class ReportingScorer:
    """A hook reporting the analysis in `details`, as the cascade does.

    `details` defaults empty, which is the shape every hook had before
    the rubric: the outcome carried the score and nothing else.
    """

    def __init__(self, details: Mapping[str, Any] | None = None, score: int = 78) -> None:
        self._details = dict(details or {})
        self._score = score
        self.calls: list[Job] = []

    async def score(self, job: Job, *, preferences: SearchPreferences) -> ScoreOutcome:
        del preferences
        self.calls.append(job)
        return ScoreOutcome(score=self._score, details=dict(self._details))


class Harness:
    """The use case wired to fakes, with every fake reachable."""

    def __init__(self, *sources: JobSource, scorer: Any | None = None) -> None:
        self.bus = FakeEventBus()
        self.use_case = DiscoverJobsUseCase(
            sources=tuple(sources),
            fx_provider=FakeFXRateProvider(),
            event_bus=self.bus,
            search_run_store=FakeSearchRunStore(),
            search_matrix_store=FakeSearchMatrixStore(),
            job_store=FakeJobStore(),
            compliance=FakeCompliancePolicy(),
            scorer=scorer,
            clock=FrozenClock(start=NOW),
            id_generator=SequentialGenerator(prefix="job"),
        )

    async def run(self, **overrides: Any) -> Any:
        fields: dict[str, Any] = {
            "included_roles": ("Backend Engineer",),
            "limits": SearchLimits(discover=50, shortlist=25, prepare=10, submit=5),
        }
        fields.update(overrides)
        return await self.use_case.execute(
            candidate_id=CANDIDATE,
            preferences=SearchPreferences(**fields),
            run_key=RUN_KEY,
            trace_id=TRACE_ID,
        )


# ---------------------------------------------------------------------------
# An analysis, and its bounded projection
# ---------------------------------------------------------------------------


def _rubric() -> tuple[DimensionScore, ...]:
    """The five dimensions, each with the evidence and the gaps it cites.

    Deliberately carrying evidence and gaps: the wire projection has to
    drop them, and a rubric without them could not show that.
    """
    tiers = (EVIDENCE_SUPPORTED, EVIDENCE_PARTIAL, EVIDENCE_UNKNOWN)
    return tuple(
        DimensionScore(
            dimension=dimension,
            score=1 + index,
            evidence_tier=tiers[index % 3],
            evidence=(f"fact-{index}",),
            gaps=(f"check {dimension}",),
        )
        for index, dimension in enumerate(sorted(SCORING_DIMENSIONS))
    )


def _analysis(**overrides: Any) -> dict[str, Any]:
    """`FitScore.to_dict()`, the analysis the cascade puts in `details`."""
    fit = FitScore(
        fit_score=78,
        confidence=0.9,
        strengths=("Python experience",),
        required_match=0.75,
        preferred_match=0.5,
        dimension_scores=_rubric(),
    )
    fields = fit.to_dict()
    fields.update(overrides)
    return fields


def _expected() -> tuple[dict[str, Any], ...]:
    return tuple(
        {
            "dimension": dimension.dimension,
            "score": dimension.score,
            "evidence_tier": dimension.evidence_tier,
        }
        for dimension in _rubric()
    )


def _scored_payload(harness: Harness, scorer: ReportingScorer) -> dict[str, Any]:
    """The payload the cycle published, next to the posting it was for.

    The job id comes from the hook's own record of what it scored, so a
    change to id generation cannot make an additive claim accidentally
    pass, and cannot make a real one fail.
    """
    (event,) = harness.bus.scored()
    assert str(scorer.calls[0].id) == event.payload["job_id"]
    return dict(event.payload)


# ---------------------------------------------------------------------------
# The rubric, published
# ---------------------------------------------------------------------------


async def test_the_pipeline_publishes_the_five_dimensions_with_their_tiers() -> None:
    harness = Harness(FakeSource([_raw_job(index=0)]), scorer=ReportingScorer(_analysis()))

    summary = await harness.run()

    assert summary.scored == 1
    (event,) = harness.bus.scored()
    assert list(event.payload["dimension_scores"]) == list(_expected())
    assert {entry["dimension"] for entry in event.payload["dimension_scores"]} == set(
        SCORING_DIMENSIONS
    )


async def test_the_published_rubric_is_bounded_to_names_scores_and_tiers() -> None:
    harness = Harness(FakeSource([_raw_job(index=0)]), scorer=ReportingScorer(_analysis()))

    await harness.run()

    (event,) = harness.bus.scored()
    assert set(event.payload) == {"job_id", "score", "dimension_scores"}
    for entry in event.payload["dimension_scores"]:
        # No free text rides on the event: the citations name career facts
        # and the gaps are prose, and an event is read at a glance.
        assert set(entry) == {"dimension", "score", "evidence_tier"}


async def test_the_rubric_travels_for_every_posting_the_hook_scores() -> None:
    """The rubric is per outcome, not a run-level tag: three postings, three events."""
    harness = Harness(
        FakeSource([_raw_job(index=index, company=f"c{index}") for index in range(3)]),
        scorer=ReportingScorer(_analysis()),
    )

    summary = await harness.run()

    events = harness.bus.scored()
    assert summary.scored == 3
    assert len(events) == 3
    assert all(list(event.payload["dimension_scores"]) == list(_expected()) for event in events)


async def test_a_v1_analysis_publishes_nothing_extra() -> None:
    """The pre-rubric analysis: a details mapping with no `dimension_scores`."""
    analysis = _analysis()
    analysis.pop("dimension_scores")
    harness = Harness(FakeSource([_raw_job(index=0)]), scorer=ReportingScorer(analysis))

    await harness.run()

    (event,) = harness.bus.scored()
    assert "dimension_scores" not in event.payload


# ---------------------------------------------------------------------------
# Additive: nothing else about the payload changes
# ---------------------------------------------------------------------------


async def test_a_hook_reporting_no_analysis_publishes_the_old_payload() -> None:
    """`ScoreOutcome` with no details is what every pre-rubric hook returned."""
    scorer = ReportingScorer(score=77)
    harness = Harness(FakeSource([_raw_job(index=0)]), scorer=scorer)

    await harness.run()

    assert _scored_payload(harness, scorer) == {"job_id": str(scorer.calls[0].id), "score": 77}


async def test_a_hook_whose_details_are_prose_publishes_the_old_payload() -> None:
    """`details` is free-form by design, so its shape is read, never assumed."""
    scorer = ReportingScorer({"dimension_scores": "all five, roughly"})
    harness = Harness(FakeSource([_raw_job(index=0)]), scorer=scorer)

    await harness.run()

    assert _scored_payload(harness, scorer) == {"job_id": str(scorer.calls[0].id), "score": 78}


async def test_a_rubric_with_a_non_mapping_entry_publishes_the_old_payload() -> None:
    fabricated = _analysis()
    fabricated["dimension_scores"] = ["cv_match", "target_alignment"]
    scorer = ReportingScorer(fabricated)
    harness = Harness(FakeSource([_raw_job(index=0)]), scorer=scorer)

    await harness.run()

    assert _scored_payload(harness, scorer) == {"job_id": str(scorer.calls[0].id), "score": 78}


async def test_without_a_scorer_nothing_is_published_at_all() -> None:
    """The stage is off, so the event is absent rather than empty of the rubric."""
    harness = Harness(FakeSource([_raw_job(index=0)]))

    summary = await harness.run()

    assert summary.scored == 0
    assert harness.bus.scored() == []


async def test_the_old_payload_is_the_payload_it_always_was() -> None:
    """The additive claim, stated against the shape a v1 subscriber reads."""
    scorer = ReportingScorer(score=77)
    harness = Harness(FakeSource([_raw_job(index=0)]), scorer=scorer)

    await harness.run()

    event_payload = {
        "job_id": str(scorer.calls[0].id),
        "score": 77,
    }
    assert _scored_payload(harness, scorer) == event_payload
    assert "dimension_scores" not in _scored_payload(harness, scorer)


# ---------------------------------------------------------------------------
# One reader, two publishers
# ---------------------------------------------------------------------------


async def test_both_publishers_publish_the_same_event_from_the_same_outcome() -> None:
    """`a subscriber cannot tell which produced a score`, stated as a test.

    The pipeline's event is the one it actually published on a real cycle;
    the task's is built by its own `_scored_event` from the same job, the
    same outcome, the same clock and the same trace. The two are compared
    whole — payload, trace, candidate and job — because "the rubric is
    there twice" is not the claim; indistinguishability is.
    """
    from app.workers.scoring import _scored_event

    scorer = ReportingScorer(_analysis())
    harness = Harness(FakeSource([_raw_job(index=0)]), scorer=scorer)
    await harness.run()
    (published,) = harness.bus.scored()

    (job,) = scorer.calls
    outcome = ScoreOutcome(score=78, details=_analysis())
    built = _scored_event(
        candidate_id=CANDIDATE,
        job=job,
        outcome=outcome,
        trace_id=TRACE_ID,
        clock=FrozenClock(start=NOW),
    )

    assert published.payload == built.payload
    assert published.name == built.name == JOB_SCORED
    assert published.trace_id == built.trace_id
    assert published.candidate_id == built.candidate_id
    assert published.job_id == built.job_id


def test_the_pipeline_reads_the_rubric_it_publishes_and_the_task_reads_the_same_one() -> None:
    """The shared reader is shared, not copied.

    Two copies of this function would drift — one gains a key the other
    never reads — and the drift is invisible until a deployment watching
    the stream sees a breakdown from one producer and a number from the
    other. Importing from the worker is impossible anyway: `app.application`
    may not import `celery`, which `app.workers.scoring` pulls in.
    """
    import app.workers.scoring as scoring

    assert scoring.reported_rubric is reported_rubric
