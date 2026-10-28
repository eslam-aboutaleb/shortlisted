"""Unit tests: a worker task wraps a use case, and its retries are real.

The trap these tests exist to avoid: a task that ignores its arguments, and a
test that only proves `task_always_eager` returned something. So every test here
either varies an argument and observes the behaviour move, or counts deliveries.

Three things are proved:

* a discovery delivery calls `DiscoverJobsUseCase` with *the* candidate and *the*
  run key from its payload, writes a `workflow_runs` row, and records the
  counters — proved against the real use case with in-memory stores;
* a transient failure is retried by Celery for real: the use case is entered
  three times, each attempt's number and delay are on the run, and the delay
  grows;
* a permanent failure is never retried: one delivery, and the run is `FAILED`
  with the taxonomy code.

Requests cross the queue as JSON, so every test builds its payload with
`json.loads(json.dumps(...))`. Passing a dataclass straight to an eager task
would hide a payload that a real broker cannot carry.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from app.config.settings import load_settings
from app.domain.common.clock import FrozenClock, SequentialGenerator
from app.domain.common.errors import (
    BlockedError,
    NeedsUserActionError,
    PermanentError,
    TransientError,
    UnknownError,
)
from app.domain.common.ids import CandidateId
from app.domain.job.events import ScoreOutcome
from app.domain.job_search.preferences import SearchLimits, SearchPreferences
from app.domain.ports import FXRate, JobQuery, JobRecord, RawJob
from app.infrastructure.browser.checkpoint_store import InMemorySessionCheckpointStore
from app.infrastructure.db.mappers.job import job_to_record
from app.workers.checkpoints import (
    STATUS_FAILED,
    STATUS_SUCCEEDED,
    InMemoryWorkflowRunStore,
    WorkflowEventName,
    decide_retry,
)

LLM_MODELS: dict[str, str] = {
    "extraction": "test/extraction",
    "classification": "test/classification",
    "embeddings": "test/embeddings",
    "job_matching": "test/matching",
    "answer_generation": "test/answers",
    "validation": "test/validation",
}

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
CANDIDATE = CandidateId("candidate-1")
OTHER_CANDIDATE = CandidateId("candidate-2")

pytestmark = pytest.mark.unit


def _settings(**overrides: Any) -> Any:
    return load_settings(_env_file=None, llm={"models": LLM_MODELS}, **overrides)


def _prefs(**overrides: Any) -> SearchPreferences:
    """Preferences the funnel actually keeps a posting for."""
    fields: dict[str, Any] = {
        "included_roles": ("AI Engineer",),
        "limits": SearchLimits(discover=50, shortlist=25, prepare=10, submit=5),
    }
    fields.update(overrides)
    return SearchPreferences(**fields)


def _wire(payload: Mapping[str, Any]) -> dict[str, Any]:
    """A task argument as a real broker would carry it."""
    return json.loads(json.dumps(payload))


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


@dataclass
class FakeUnitOfWork:
    """A unit of work over in-memory repositories, one transaction per entry."""

    repositories: Any = None
    entered: int = 0

    def __post_init__(self) -> None:
        self.search_runs = _SearchRunStore()
        self.search_matrix = _MatrixStore()
        self.job_store = _JobStore()
        self.job_matches = _MatchStore()
        self.settings = _SettingsStore()
        from app.infrastructure.db.repositories.in_memory._base import MemorySession
        from app.infrastructure.db.repositories.in_memory.tool_connection import (
            InMemoryToolConnectionRepository,
        )

        self.tool_connections = InMemoryToolConnectionRepository(MemorySession())
        self._bucket = _Bucket(self)
        self.repositories = _Bucket(self)

    def __call__(self) -> _Entered:
        return _Entered(self)


class _Entered:
    def __init__(self, uow: FakeUnitOfWork) -> None:
        self._uow = uow
        self.repositories = uow.repositories
        self.session = object()

    async def __aenter__(self) -> _Entered:
        self._uow.entered += 1
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def commit(self) -> None:
        return None


class _Bucket:
    def __init__(self, uow: FakeUnitOfWork) -> None:
        self._uow = uow

    def __getattr__(self, name: str) -> Any:
        return getattr(self._uow, name)


@dataclass
class _SearchRunStore:
    rows: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)

    async def find_run(
        self, *, candidate_id: CandidateId, run_key: str
    ) -> Mapping[str, Any] | None:
        return self.rows.get((str(candidate_id), run_key))

    async def find_last_run(self, *, candidate_id: CandidateId) -> Mapping[str, Any] | None:
        """The candidate's most recent row by `window_end`, mirroring the port."""
        mine = [row for (owner, _), row in self.rows.items() if owner == str(candidate_id)]
        return max(mine, key=lambda row: row["window_end"]) if mine else None

    async def insert_run(self, *, run: Mapping[str, Any]) -> None:
        key = (str(run["candidate_id"]), str(run["run_key"]))
        if key in self.rows:
            raise PermanentError("a search_runs row already exists for this run_key")
        self.rows[key] = dict(run)


@dataclass
class _MatrixStore:
    replacements: list[str] = field(default_factory=list)

    async def replace_matrix(
        self,
        *,
        candidate_id: CandidateId,
        run_key: str,
        entries: Sequence[Mapping[str, Any]],
    ) -> None:
        self.replacements.append(run_key)


@dataclass
class _JobStore:
    saved: list[list[Any]] = field(default_factory=list)

    async def save_discovered(
        self,
        *,
        candidate_id: CandidateId,
        jobs: Sequence[Any],
        discovered_at: datetime,
    ) -> list[JobRecord]:
        self.saved.append(list(jobs))
        return [
            job_to_record(job, candidate_id=candidate_id, discovered_at=discovered_at)
            for job in jobs
        ]


@dataclass
class _MatchStore:
    """The `job_matches` port, recording what the cycle stored."""

    records: list[Any] = field(default_factory=list)

    async def upsert(self, record: Any) -> Any:
        self.records.append(record)
        return record


@dataclass
class _SettingsStore:
    rows: dict[str, Any] = field(default_factory=dict)

    async def get(self, candidate_id: CandidateId) -> Any:
        stored = self.rows.get(str(candidate_id))
        return None if stored is None else (stored,)


class RecordingBus:
    """An event bus that keeps every event it was handed."""

    def __init__(self) -> None:
        self.published: list[Any] = []

    async def publish(self, event: Any) -> None:
        self.published.append(event)


class FakeSource:
    """A source returning a fixed payload, and counting its searches."""

    name = "fake"

    def __init__(self, jobs: Sequence[RawJob] | None = None) -> None:
        self._jobs = list(jobs or [])
        self.searches: list[JobQuery] = []
        self.fetched: list[str] = []

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return True

    async def search(self, query: JobQuery) -> list[RawJob]:
        self.searches.append(query)
        return list(self._jobs)

    async def get_job(self, job_url: str) -> RawJob:
        self.fetched.append(job_url)
        return self._jobs[0]

    async def supports_application(self) -> bool:
        return False

    async def close(self) -> None:
        return None


class FakeFX:
    """One fixed rate, so the salary policy is not the thing under test."""

    name = "fake-fx"

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return True

    async def get_rate(self, base: str, quote: str) -> FXRate:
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


class ExplodingSource(FakeSource):
    """A source that fails a fixed number of times, then succeeds."""

    def __init__(self, *, failures: int, error: type[Exception] = TransientError) -> None:
        super().__init__()
        self._failures = failures
        self._error = error
        self.attempts = 0

    async def search(self, query: JobQuery) -> list[RawJob]:
        self.attempts += 1
        if self.attempts <= self._failures:
            raise self._error("the source is unreachable")
        return []


class ExplodingBus(RecordingBus):
    """An event bus that fails the first `failures` publishes, then works.

    The pipeline's own retry is scoped to a failing *source*: it re-asks a
    source and skips it when the budget is spent, so an injected source
    failure settles inside the cycle and never reaches the worker's loop.
    Every other port the cycle touches - the bus, the FX provider, the
    scorer - has no such protection, which is what makes one of them the
    place to exercise the *worker*'s retry policy.
    """

    def __init__(self, *, failures: int, error: type[Exception] = TransientError) -> None:
        super().__init__()
        self._failures = failures
        self._error = error
        self.publishes = 0

    async def publish(self, event: Any) -> None:
        self.publishes += 1
        if self.publishes <= self._failures:
            raise self._error("the event bus is unreachable")
        self.published.append(event)


def _raw() -> RawJob:
    return RawJob(
        source="fake",
        external_id="ext-1",
        title="Backend Engineer",
        company_raw="Example",
        description_html="<p>Build things.</p>",
        location_raw="Cairo, Egypt",
        remote=False,
        employment_type="full_time",
        seniority_raw="senior",
        salary_raw=None,
        currency_raw=None,
        url="https://jobs.example/1",
        posted_at=NOW,
        tags=("python",),
    )


class _RunWriterFactory:
    """Binds one in-memory run store to every unit of work."""

    def __init__(self, runs: InMemoryWorkflowRunStore) -> None:
        self._runs = runs

    def __call__(self, _uow: Any) -> InMemoryWorkflowRunStore:
        return self._runs


def _deps(
    uow: FakeUnitOfWork,
    runs: InMemoryWorkflowRunStore,
    **overrides: Any,
) -> Any:
    from app.workers.discovery import DiscoveryDeps

    return DiscoveryDeps(
        uow_factory=uow,
        run_writer=_RunWriterFactory(runs),
        sources=overrides.get("sources", (FakeSource([_raw()]),)),
        fx_provider=overrides.get("fx_provider", FakeFX()),
        events=overrides.get("events", RecordingBus()),
        settings=overrides.get("settings", _settings()),
        clock=overrides.get("clock", FrozenClock(NOW)),
        ids=overrides.get("ids", SequentialGenerator("test")),
        scorer=overrides.get("scorer"),
    )


def _attempts(runs: InMemoryWorkflowRunStore, run_id: str) -> list[dict[str, Any]]:
    return [
        event["payload"]
        for event in runs.events
        if event["run_id"] == run_id and event["name"] == WorkflowEventName.ATTEMPT
    ]


# ---------------------------------------------------------------------------
# The retry policy, on its own
# ---------------------------------------------------------------------------


def test_a_transient_failure_retries_with_a_growing_backoff() -> None:
    first = decide_retry(TransientError("blip"), attempt=1, max_attempts=5)
    third = decide_retry(TransientError("blip"), attempt=3, max_attempts=5)
    assert first.retry is True and third.retry is True
    assert first.countdown == pytest.approx(1.0)
    assert third.countdown == pytest.approx(4.0)
    assert third.countdown is not None and first.countdown is not None
    assert third.countdown > first.countdown


@pytest.mark.parametrize(
    "error",
    [
        PermanentError("no"),
        NeedsUserActionError("otp"),
        BlockedError("budget", rule="max_applications_per_day"),
    ],
)
def test_the_taxonomys_non_retryable_classes_are_never_retried(error: Exception) -> None:
    decision = decide_retry(error, attempt=1, max_attempts=5)
    assert decision.retry is False
    assert decision.countdown is None


def test_an_unclassified_failure_is_retried_exactly_once() -> None:
    assert decide_retry(UnknownError("?"), attempt=1, max_attempts=5).retry is True
    assert decide_retry(UnknownError("?"), attempt=2, max_attempts=5).retry is False
    assert decide_retry(RuntimeError("?"), attempt=1, max_attempts=5).retry is True
    assert decide_retry(RuntimeError("?"), attempt=2, max_attempts=5).retry is False


def test_the_attempt_budget_ends_a_transient_failure_too() -> None:
    decision = decide_retry(TransientError("blip"), attempt=3, max_attempts=3)
    assert decision.retry is False
    assert decision.countdown is None


# ---------------------------------------------------------------------------
# A discovery delivery
# ---------------------------------------------------------------------------


async def test_a_delivery_runs_the_pipeline_for_the_candidate_and_key_it_was_given() -> None:
    from app.workers.discovery import DiscoveryRequest, execute

    uow = FakeUnitOfWork()
    runs = InMemoryWorkflowRunStore(FrozenClock(NOW))
    deps = _deps(uow, runs)
    request = DiscoveryRequest(
        candidate_id=CANDIDATE,
        run_key="run-1",
        preferences=_prefs().to_dict(),
    )

    result = await execute(
        DiscoveryRequest.from_payload(_wire(request.to_payload())), deps, attempt=1
    )

    assert result.run_key == "run-1"
    assert result.shortlisted == 1
    assert result.discovered == 1
    assert str(uow.search_runs.rows[("candidate-1", "run-1")]["candidate_id"]) == "candidate-1"
    assert uow.search_matrix.replacements == ["run-1"]


async def test_a_delivery_uses_the_candidate_saved_preferences_when_none_are_pinned() -> None:
    from app.workers.discovery import DiscoveryRequest, execute

    uow = FakeUnitOfWork()
    uow.settings.rows["candidate-1"] = _prefs()
    runs = InMemoryWorkflowRunStore(FrozenClock(NOW))
    deps = _deps(uow, runs)

    await execute(DiscoveryRequest(candidate_id=CANDIDATE, run_key="run-2"), deps, attempt=1)

    assert ("candidate-1", "run-2") in uow.search_runs.rows


async def test_two_candidates_on_one_run_key_do_not_share_a_run() -> None:
    """The worker's candidate comes from the payload; it is not the process's."""
    from app.workers.discovery import DiscoveryRequest, execute

    uow = FakeUnitOfWork()
    runs = InMemoryWorkflowRunStore(FrozenClock(NOW))
    deps = _deps(uow, runs)

    await execute(DiscoveryRequest(candidate_id=CANDIDATE, run_key="shared"), deps, attempt=1)
    await execute(
        DiscoveryRequest(candidate_id=OTHER_CANDIDATE, run_key="shared"),
        deps,
        attempt=1,
    )

    assert sorted(uow.search_runs.rows) == [
        ("candidate-1", "shared"),
        ("candidate-2", "shared"),
    ]


async def test_a_successful_delivery_finishes_its_run_succeeded() -> None:
    from app.workers.discovery import DiscoveryRequest, execute

    uow = FakeUnitOfWork()
    runs = InMemoryWorkflowRunStore(FrozenClock(NOW))
    deps = _deps(uow, runs)

    result = await execute(
        DiscoveryRequest(candidate_id=CANDIDATE, run_key="run-3"), deps, attempt=1
    )

    run = await runs.get(result.workflow_run_id)
    assert run is not None
    assert run.status == STATUS_SUCCEEDED
    assert run.error is None
    assert run.kind == "discovery"


async def test_a_replay_of_a_recorded_run_key_searches_nothing() -> None:
    from app.workers.discovery import DiscoveryRequest, execute

    uow = FakeUnitOfWork()
    runs = InMemoryWorkflowRunStore(FrozenClock(NOW))
    source = FakeSource([_raw()])
    deps = _deps(uow, runs, sources=(source,))

    await execute(DiscoveryRequest(candidate_id=CANDIDATE, run_key="run-4"), deps, attempt=1)
    first_searches = len(source.searches)
    replay = await execute(
        DiscoveryRequest(candidate_id=CANDIDATE, run_key="run-4"), deps, attempt=1
    )

    assert len(source.searches) == first_searches
    assert replay.replayed is True


async def test_the_task_publishes_the_pipeline_events_onto_the_bus_it_was_given() -> None:
    from app.workers.discovery import DiscoveryRequest, execute

    bus = RecordingBus()
    runs = InMemoryWorkflowRunStore(FrozenClock(NOW))
    deps = _deps(FakeUnitOfWork(), runs, events=bus)

    await execute(
        DiscoveryRequest(candidate_id=CANDIDATE, run_key="run-5", preferences=_prefs().to_dict()),
        deps,
        attempt=1,
    )

    names = [event.name for event in bus.published]
    assert "job.discovered" in names


# ---------------------------------------------------------------------------
# Retries, through Celery, for real
# ---------------------------------------------------------------------------


class _RetryProbe:
    """A bound-task stand-in that records what the task asked of Celery."""

    def __init__(self) -> None:
        self.request = type("Request", (), {"retries": 0, "id": "celery-probe"})()
        self.retried: list[float | None] = []
        self._attempt = 0

    def retry(
        self,
        *,
        exc: BaseException | None = None,
        countdown: float | None = None,
    ) -> Exception:
        self.retried.append(countdown)
        self._attempt += 1
        self.request.retries = self._attempt
        raise type("R", (), {})() if False else _RetrySignalError(countdown)


class _RetrySignalError(Exception):
    """What `self.retry` means: this delivery is done, another one is queued."""

    def __init__(self, countdown: float | None) -> None:
        super().__init__("retry")
        self.countdown = countdown


def test_a_transient_failure_schedules_a_retry_with_the_recorded_backoff() -> None:
    """Proves the retry happened: the task asked Celery for one, with a delay.

    The failure is injected on the event bus rather than the source. The
    discovery pipeline re-asks a failing source itself, so a source blip is
    settled inside the cycle and this loop never sees it; an unprotected port
    is what leaves the decision to the worker.
    """
    import asyncio

    from app.workers.discovery import DiscoveryRequest, execute

    uow = FakeUnitOfWork()
    runs = InMemoryWorkflowRunStore(FrozenClock(NOW))
    probe = _RetryProbe()
    deps = _deps(uow, runs, events=ExplodingBus(failures=99))
    request = DiscoveryRequest(
        candidate_id=CANDIDATE, run_key="run-retry", preferences=_prefs().to_dict()
    )

    with pytest.raises(_RetrySignalError) as signalled:
        asyncio.run(
            execute(
                request,
                deps,
                attempt=probe.request.retries + 1,
                task=probe,
            )
        )

    assert probe.retried == [1.0]
    assert signalled.value.countdown == 1.0


def test_a_permanent_failure_asks_for_no_retry_and_leaves_the_run_failed() -> None:
    import asyncio

    from app.workers.discovery import DiscoveryRequest, execute

    uow = FakeUnitOfWork()
    runs = InMemoryWorkflowRunStore(FrozenClock(NOW))
    probe = _RetryProbe()
    deps = _deps(uow, runs, events=ExplodingBus(failures=99, error=PermanentError))

    with pytest.raises(PermanentError):
        asyncio.run(
            execute(
                DiscoveryRequest(
                    candidate_id=CANDIDATE,
                    run_key="run-perm",
                    preferences=_prefs().to_dict(),
                ),
                deps,
                attempt=probe.request.retries + 1,
                task=probe,
            )
        )

    assert probe.retried == []
    run = next(iter(runs.runs.values()))
    assert run.status == STATUS_FAILED
    assert run.error == "permanent"
    assert _attempts(runs, run.id)[-1]["retry"] is False


def test_celery_really_re_delivers_a_transient_failure_until_it_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The end-to-end proof, in eager mode.

    `task_always_eager` re-runs a task when it calls `self.retry`, so a bus
    that fails twice and then works must be entered three times, with the
    attempt counter climbing and the run carrying every attempt. A test that
    only asserted the final return value would pass even if `self.retry`
    were a no-op.

    The failure is injected on the bus because the pipeline absorbs a source
    failure by design: it would re-ask the source and record the cycle
    successful, and the worker's loop would never be reached.
    """
    from app.infrastructure.queue import celery_app as celery_module

    monkeypatch.setattr(celery_module.celery_app.conf, "task_always_eager", True)
    monkeypatch.setattr(celery_module.celery_app.conf, "task_eager_propagates", False)
    monkeypatch.setattr(celery_module.celery_app.conf, "task_retry_backoff", False)
    monkeypatch.setattr(celery_module.celery_app.conf, "task_retry_backoff_max", 1)

    uow = FakeUnitOfWork()
    runs = InMemoryWorkflowRunStore(FrozenClock(NOW))
    source = FakeSource([_raw()])
    bus = ExplodingBus(failures=2)
    deps = _deps(uow, runs, sources=(source,), events=bus)
    from app.workers import discovery as discovery_module

    monkeypatch.setattr(
        discovery_module, "DiscoveryDeps", type("D", (), {"of": staticmethod(lambda _r: deps)})
    )
    monkeypatch.setattr(
        discovery_module,
        "get_runtime",
        lambda: None,
    )
    payload = _wire(
        {
            "candidate_id": str(CANDIDATE),
            "run_key": "run-eager",
            "preferences": _prefs().to_dict(),
            "trace_id": None,
        }
    )

    outcome = discovery_module.run_discovery.apply(args=(payload,))

    assert outcome.state == "SUCCESS", "the third delivery succeeded"
    assert len(source.searches) == 3, "eager mode must re-enter the task once per retry"
    assert bus.publishes >= 3, "each of the failing deliveries died publishing; the last did not"
    assert bus.published, "the delivery that worked also published what it found"
    failures = [
        event["payload"] for event in runs.events if event["name"] == WorkflowEventName.ATTEMPT
    ]
    assert [event["attempt"] for event in failures] == [1, 2, 3]
    assert [event["retry"] for event in failures] == [True, True, False], (
        "the first two attempts asked for a retry; the third was the one that worked"
    )
    backoffs = [event["countdown"] for event in failures]
    assert backoffs[0] == pytest.approx(1.0)
    assert backoffs[1] == pytest.approx(2.0)
    assert backoffs[2] is None
    assert ("candidate-1", "run-eager") in uow.search_runs.rows
    by_status = sorted(run.status for run in runs.runs.values())
    assert by_status == [STATUS_FAILED, STATUS_FAILED, STATUS_SUCCEEDED], (
        "each delivery opened its own run row; two failed and one closed"
    )
    assert {run.error for run in runs.runs.values() if run.status == STATUS_FAILED} == {"transient"}


# ---------------------------------------------------------------------------
# Enrichment
# ---------------------------------------------------------------------------


async def test_enrichment_refetches_through_the_source_and_normalizes_with_the_pipeline() -> None:
    from app.workers.enrichment import EnrichmentDeps, EnrichmentRequest, execute

    uow = FakeUnitOfWork()
    runs = InMemoryWorkflowRunStore(FrozenClock(NOW))
    source = FakeSource([_raw()])
    deps = EnrichmentDeps(
        uow_factory=uow,
        run_writer=_RunWriterFactory(runs),
        sources=(source,),
        events=RecordingBus(),
        settings=_settings(),
        clock=FrozenClock(NOW),
        ids=SequentialGenerator("test"),
    )

    result = await execute(
        EnrichmentRequest(
            candidate_id=CANDIDATE,
            job_url="https://jobs.example/1",
            source_name="fake",
        ),
        deps,
        attempt=1,
    )

    assert source.fetched == ["https://jobs.example/1"]
    assert result.job_id
    assert len(uow.job_store.saved) == 1
    assert uow.job_store.saved[0][0].title == "Backend Engineer"
    run = await runs.get(result.workflow_run_id)
    assert run is not None and run.status == STATUS_SUCCEEDED


async def test_enrichment_refuses_an_unregistered_source_by_name() -> None:
    from app.workers.enrichment import EnrichmentDeps, EnrichmentRequest, execute

    runs = InMemoryWorkflowRunStore(FrozenClock(NOW))
    deps = EnrichmentDeps(
        uow_factory=FakeUnitOfWork(),
        run_writer=_RunWriterFactory(runs),
        sources=(FakeSource([_raw()]),),
        events=RecordingBus(),
        settings=_settings(),
        clock=FrozenClock(NOW),
        ids=SequentialGenerator("test"),
    )

    with pytest.raises(PermanentError) as refused:
        await execute(
            EnrichmentRequest(
                candidate_id=CANDIDATE,
                job_url="https://jobs.example/1",
                source_name="nope",
            ),
            deps,
            attempt=1,
        )

    assert refused.value.details["source_name"] == "nope"


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


class _Loader:
    def __init__(self, jobs: Sequence[Any]) -> None:
        self._jobs = list(jobs)
        self.asked: list[tuple[str, tuple[str, ...]]] = []

    async def postings(
        self, *, candidate_id: CandidateId, job_ids: Sequence[str] = ()
    ) -> tuple[Any, ...]:
        self.asked.append((str(candidate_id), tuple(job_ids)))
        return tuple(self._jobs)


class _Scorer:
    """A scorer that records which postings it was asked about."""

    name = "fake-scorer"

    def __init__(self, score: int = 77) -> None:
        self.fixed = score
        self.calls: list[Any] = []

    async def score(
        self,
        job: Any,
        *,
        preferences: SearchPreferences,
    ) -> ScoreOutcome:
        self.calls.append(job)
        return ScoreOutcome(score=self.fixed)


def _scored_job() -> Any:
    from app.application.job.discovery import normalize_raw_job

    return normalize_raw_job(_raw(), id_generator=SequentialGenerator("job"))


def _scoring_deps(runs: InMemoryWorkflowRunStore, **overrides: Any) -> Any:
    from app.workers.scoring import ScoringDeps

    return ScoringDeps(
        uow_factory=overrides.get("uow", FakeUnitOfWork()),
        run_writer=_RunWriterFactory(runs),
        events=overrides.get("events", RecordingBus()),
        settings=_settings(),
        clock=FrozenClock(NOW),
        ids=SequentialGenerator("test"),
        scorer=overrides.get("scorer"),
        loader=overrides.get("loader"),
    )


async def test_scoring_publishes_one_job_scored_event_per_posting() -> None:
    from app.workers.scoring import ScoringRequest, execute

    runs = InMemoryWorkflowRunStore(FrozenClock(NOW))
    bus = RecordingBus()
    scorer = _Scorer()
    job = _scored_job()
    deps = _scoring_deps(runs, scorer=scorer, loader=_Loader([job]), events=bus)

    result = await execute(
        ScoringRequest(candidate_id=CANDIDATE, job_ids=(str(job.id),)),
        deps,
        attempt=1,
    )

    assert result.scored == 1
    assert [event.name for event in bus.published] == ["job.scored"]
    assert bus.published[0].payload["score"] == 77
    assert result.scores == {str(job.id): 77}


async def test_scoring_asks_the_loader_for_exactly_the_requested_postings() -> None:
    from app.workers.scoring import ScoringRequest, execute

    runs = InMemoryWorkflowRunStore(FrozenClock(NOW))
    loader = _Loader([_scored_job()])
    deps = _scoring_deps(runs, scorer=_Scorer(), loader=loader)

    await execute(
        ScoringRequest(candidate_id=CANDIDATE, job_ids=("a", "b")),
        deps,
        attempt=1,
    )

    assert loader.asked == [("candidate-1", ("a", "b"))]


async def test_scoring_without_a_wired_scorer_scores_nothing_and_still_succeeds() -> None:
    from app.workers.scoring import ScoringRequest, execute

    runs = InMemoryWorkflowRunStore(FrozenClock(NOW))
    deps = _scoring_deps(runs, scorer=None, loader=_Loader([_scored_job()]))

    result = await execute(ScoringRequest(candidate_id=CANDIDATE), deps, attempt=1)

    assert result.scored == 0
    run = await runs.get(result.workflow_run_id)
    assert run is not None and run.status == STATUS_SUCCEEDED


# ---------------------------------------------------------------------------
# Payloads
# ---------------------------------------------------------------------------


def test_a_request_survives_a_json_round_trip_unchanged() -> None:
    from app.workers.applications import ApplicationRequest
    from app.workers.discovery import DiscoveryRequest
    from app.workers.enrichment import EnrichmentRequest
    from app.workers.scoring import ScoringRequest

    requests = [
        DiscoveryRequest(
            candidate_id=CANDIDATE, run_key="run-1", preferences={"roles": ["x"]}, trace_id="t-1"
        ),
        EnrichmentRequest(candidate_id=CANDIDATE, job_url="https://x.test/1", source_name="fake"),
        ScoringRequest(candidate_id=CANDIDATE, job_ids=("a", "b")),
        ApplicationRequest(
            application_id="11111111-1111-1111-1111-111111111111",  # type: ignore[arg-type]
            candidate_id=CANDIDATE,
            resume_token="tok",
            answers={"field": "value"},
        ),
    ]
    for request in requests:
        payload = request.to_payload()
        assert type(request).from_payload(_wire(payload)) == request


def test_an_unreadable_payload_is_refused_rather_than_defaulted() -> None:
    from app.workers.discovery import DiscoveryRequest

    with pytest.raises(ValueError):
        DiscoveryRequest.from_payload({"run_key": "run-1"})


def test_the_scheduled_task_is_the_one_the_routes_send_to_the_discovery_queue() -> None:
    from app.infrastructure.queue.celery_app import celery_app
    from app.workers.discovery import (
        BEAT_TASK,
        TASK_NAME,
        run_discovery,
        scheduled_discovery,
    )

    assert celery_app.conf.task_routes["app.workers.discovery.*"] == {"queue": "discovery"}
    assert run_discovery.name == TASK_NAME
    assert scheduled_discovery.name == BEAT_TASK
    # By name, not by object identity. `test_celery_app` reloads the celery_app
    # module, which builds a second Celery instance; a task module imported
    # before that reload stays bound to the first one, so identity would fail
    # or pass purely on collection order.
    assert TASK_NAME in celery_app.tasks
    assert BEAT_TASK in celery_app.tasks


def test_the_beat_schedule_runs_the_configured_cron_and_not_a_literal() -> None:
    from celery.schedules import crontab

    from app.infrastructure.queue.celery_app import create_celery_app
    from app.workers.discovery import BEAT_TASK

    configured = _settings(queue={"discovery_cron": "17 3 * * *"})
    entry = create_celery_app(configured).conf.beat_schedule["scheduled-discovery"]
    assert entry["task"] == BEAT_TASK
    assert entry["schedule"] == crontab.from_string("17 3 * * *")

    other = _settings(queue={"discovery_cron": "*/5 * * * *"})
    assert create_celery_app(other).conf.beat_schedule["scheduled-discovery"][
        "schedule"
    ] == crontab.from_string("*/5 * * * *")


async def test_a_beat_tick_enqueues_one_cycle_per_candidate_with_the_saved_preferences() -> None:
    from app.workers.discovery import ScheduleDeps, schedule

    enqueued: list[Any] = []

    async def candidates() -> tuple[CandidateId, ...]:
        return (CANDIDATE, OTHER_CANDIDATE)

    deps = ScheduleDeps(
        enqueue=lambda request: (enqueued.append(request), "task-1")[1],
        clock=FrozenClock(NOW),
        candidates=candidates,
    )

    outcome = await schedule(deps)

    assert sorted(outcome["candidates"]) == ["candidate-1", "candidate-2"]
    assert {request.run_key for request in enqueued} == {outcome["run_key"]}
    assert enqueued[0].preferences is None, "the cycle reads the saved preferences itself"
    assert outcome["task_ids"] == ["task-1", "task-1"]


async def test_a_beat_tick_runs_only_for_the_candidates_it_was_asked_for() -> None:
    from app.workers.discovery import ScheduleDeps, schedule

    enqueued: list[Any] = []
    deps = ScheduleDeps(
        enqueue=lambda request: (enqueued.append(request), "task-2")[1],
        clock=FrozenClock(NOW),
    )

    outcome = await schedule(deps, candidate_ids=(OTHER_CANDIDATE,))

    assert outcome["candidates"] == [str(OTHER_CANDIDATE)]
    assert enqueued[0].candidate_id == OTHER_CANDIDATE


async def test_two_ticks_in_the_same_minute_share_one_run_key() -> None:
    from app.workers.discovery import ScheduleDeps, schedule

    enqueued: list[Any] = []
    deps = ScheduleDeps(
        enqueue=lambda request: (enqueued.append(request), "task-3")[1],
        clock=FrozenClock(NOW),
    )
    await schedule(deps, candidate_ids=(CANDIDATE,))
    await schedule(deps, candidate_ids=(CANDIDATE,))

    assert enqueued[0].run_key == enqueued[1].run_key


def test_the_checkpoint_store_a_worker_writes_through_is_plans() -> None:
    """The engine's own checkpoint port, not a worker's second implementation."""
    from app.application.application.execute import SessionCheckpointStore
    from app.infrastructure.browser.checkpoint_store import (
        InMemorySessionCheckpointStore,
        SqlSessionCheckpointStore,
    )

    assert isinstance(InMemorySessionCheckpointStore(), SessionCheckpointStore)
    assert hasattr(SqlSessionCheckpointStore, "save")
    assert hasattr(SqlSessionCheckpointStore, "load")


def test_the_worker_checkpoints_the_position_the_engine_reported() -> None:
    """A run's resume point is the engine's own `ExecutionCheckpoint` payload."""
    from app.application.application.interrupts import ExecutionCheckpoint, ExecutionPhase
    from app.domain.common.ids import ApplicationId, SessionId

    position = ExecutionCheckpoint(
        application_id=ApplicationId("11111111-1111-1111-1111-111111111111"),
        session_id=SessionId("22222222-2222-2222-2222-222222222222"),
        step_index=3,
        url="https://ats.test/step-3",
        phase=ExecutionPhase.FILLED,
        ats_name="greenhouse",
        occurred_at=NOW,
    )
    store = InMemorySessionCheckpointStore()
    import asyncio

    asyncio.run(store.save(position))
    assert (
        asyncio.run(
            store.load(application_id=position.application_id, session_id=position.session_id)
        )
        == position
    )
