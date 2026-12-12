"""Discovery trigger endpoints (spec §14, §59, §66, §73).

`POST /api/search` starts one discovery cycle and answers with the run's id;
`GET /api/discovery/runs` reports the candidate's runs with their stage
progress. Nothing here decides anything a discovery run decides: the cycle
itself is `DiscoverJobsUseCase`, reached through its own ports, and this
module only owns the HTTP shape, the idempotency gate and the progress the
run list shows.

**The request does not block, and that is temporary.** Discovery is expensive
- it searches every source with every query of the expanded matrix - so the
endpoint hands the cycle to an `asyncio` task and answers immediately, and
progress travels over the existing SSE stream instead. A queue is
where this belongs: the worker takes the task, the run survives
an API restart, and nothing in this module has to change to say so, because
the run's identity is `search_runs.run_key` and its progress is read from the
database.

Three properties the shape has to keep while that is true:

* **A held task.** `asyncio` keeps only a weak reference to a running task, so
  the task is held in `_RunRegistry` for its whole life - that reference is
  what stops it being collected mid-flight, and it is what the shutdown sweep
  cancels. Discovery runs hold a database session, so a run outliving the
  process would leak one.
* **Idempotency that is real.** `search_runs.run_key` is unique, and the
  pipeline replays a recorded run rather than searching again. Two posts with
  one key therefore produce one run: the second finds the row, or finds the
  key claimed by a run already in flight, and answers with that run. The
  constraint is the last line of defence for a second process, not the
  mechanism - a `UniqueViolationError` must never surface as a 500.
* **Candidate scoping.** A run list is scoped to the principal. Another
  candidate's run is not merely filtered out of the response; it is never
  selected.

Two ports are optional rather than stubbed with a guess,
because a stub would answer a question nothing asked: `get_scorer` reads the
fit-scoring cascade off `app.state` and is `None` until the composition root
builds one
(the pipeline stops at the shortlist without it, and `job.scored` is then
simply not published), and `get_fx_provider` answers "no rate" for every pair
until a real provider is wired, which the salary policy turns into
`SALARY_UNKNOWN` rather than a fabricated conversion. A provider is built from
`FXSettings.default_provider` — Frankfurter, when that is the name — by the
worker runtime; this process is left with the honest "no rate" answer.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter, Depends, FastAPI, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.application.connections.effective import (
    CapabilityUnavailableError,
    EffectiveCapabilityResolver,
    guard_sources,
)
from app.application.job.discovery import DiscoverJobsUseCase, DiscoverySummary
from app.config.settings import Settings
from app.domain.common.clock import Clock, IdGenerator, SystemClock, UuidGenerator
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId
from app.domain.common.pagination import DEFAULT_PAGE_SIZE
from app.domain.common.text_norm import Seniority
from app.domain.job.events import (
    JOB_DISCOVERED,
    JOB_FILTERED,
    JOB_SCORED,
    JobScorer,
)
from app.domain.job.job import RemoteType
from app.domain.job.remote_eligibility import ISO_COUNTRIES, EligibilityPolicy
from app.domain.job_search.preferences import (
    EmploymentType,
    RemoteScope,
    SearchPreferences,
)
from app.domain.ports import (
    DomainEvent,
    EventBus,
    FXRate,
    FXRateProvider,
    JobSource,
    LLMMessage,
    LLMRequest,
)
from app.infrastructure.db.models import SearchRun as SearchRunModel
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.observability.metrics import SPONSORSHIP_SIGNALS
from app.infrastructure.sources.liveness import HttpLivenessProbe
from app.infrastructure.sources.registry import SourceRegistry
from app.interfaces.api.routers.deps import Depends_principal

if TYPE_CHECKING:
    from app.infrastructure.db.uow import _RepositoryBag

logger = logging.getLogger(__name__)

router = APIRouter(tags=["discovery"])

#: `search_runs.status` vocabulary; a live run reports the same words the
#: database column's check constraint accepts, so one run is never spelled two
#: ways.
STATUS_RUNNING = "RUNNING"
STATUS_COMPLETED = "COMPLETED"
STATUS_FAILED = "FAILED"

#: How many finished runs the process keeps for their stage progress.
#:
#: The row is the source of truth for a finished run, but `search_runs` has no
#: column for what the run scored, so the counters the run observed on the bus
#: are kept for a bounded window rather than dropped. Bounded, because this is
#: memory and a long-lived process must not grow it without limit.
MAX_TRACKED_RUNS = 64

#: Marks `app.state.shutdown` as already wrapped for this process's registry.
_SHUTDOWN_INSTALLED = "discovery_shutdown_installed"


# ---------------------------------------------------------------------------
# Dependencies
# ---------------------------------------------------------------------------


def get_uow() -> SqlAlchemyUnitOfWork:
    """FastAPI dependency: this request's transaction."""
    return SqlAlchemyUnitOfWork()


def get_task_uow() -> Callable[[], SqlAlchemyUnitOfWork]:
    """FastAPI dependency: the factory the background run opens its own with.

    A separate dependency from `get_uow` because the run outlives this
    request: it cannot borrow a transaction the request closes on the way out.
    A factory rather than a session, because the task opens and commits its own
    - and because a test can then bind both to one engine in one loop.
    """
    return SqlAlchemyUnitOfWork


def get_event_bus(request: Request) -> EventBus:
    """FastAPI dependency: the process-wide event bus the SSE stream reads."""
    return cast(EventBus, request.app.state.event_bus)


def get_clock() -> Clock:
    """FastAPI dependency: the wall clock."""
    return SystemClock()


def get_ids() -> IdGenerator:
    """FastAPI dependency: the id generator."""
    return UuidGenerator()


def get_run_registry(request: Request) -> _RunRegistry:
    """FastAPI dependency: the runs this process is executing.

    Created on first use and closed by the shutdown sweep, following the
    browser runs' pattern in `app.py`: the registry lives on `app.state` and
    the lifespan tears it down.
    """
    app = request.app
    registry = getattr(app.state, "discovery_runs", None)
    if registry is None:
        fresh = _RunRegistry()
        app.state.discovery_runs = fresh
        _install_shutdown(app, fresh)
        return fresh
    return cast(_RunRegistry, registry)


def get_sources(request: Request) -> tuple[JobSource, ...]:
    """FastAPI dependency: the registered job sources.

    Composition owns registration, so an empty registry is a normal state, not
    a wiring fault: the REST boundary reports a setup blocker instead of
    reaching for a site on its own.
    """
    registry = getattr(request.app.state, "sources", None)
    if isinstance(registry, SourceRegistry):
        return tuple(registry.job_sources())
    return ()


def get_scorer(request: Request) -> JobScorer | None:
    """FastAPI dependency: the pipeline's scoring hook, when one is wired."""
    return cast("JobScorer | None", getattr(request.app.state, "scorer", None))


def get_fx_provider(request: Request) -> FXRateProvider:
    """FastAPI dependency: the exchange-rate provider, when one is wired."""
    provider = getattr(request.app.state, "fx_provider", None)
    if provider is None:
        return _UnavailableFXRateProvider()
    return cast(FXRateProvider, provider)


class _UnavailableFXRateProvider:
    """Quotes nothing, so a cross-currency floor stays unknown.

    `None` is the port's honest answer for a pair this process cannot quote, and
    the salary policy turns it into `SALARY_UNKNOWN`. A rate written here would
    be a hard-coded exchange rate, which spec §56 forbids and no test could
    disprove; the real providers are built by the worker runtime's own
    composition.
    """

    name = "unavailable"

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return False

    async def get_rate(self, base: str, quote: str) -> FXRate | None:  # noqa: ARG002
        return None

    async def supports(self, base: str, quote: str) -> bool:  # noqa: ARG002
        return False


Depends_uow = Depends(get_uow)
Depends_task_uow = Depends(get_task_uow)
Depends_event_bus = Depends(get_event_bus)
Depends_clock = Depends(get_clock)
Depends_ids = Depends(get_ids)
Depends_run_registry = Depends(get_run_registry)
Depends_sources = Depends(get_sources)
Depends_scorer = Depends(get_scorer)
Depends_fx_provider = Depends(get_fx_provider)


# ---------------------------------------------------------------------------
# Request and response models
# ---------------------------------------------------------------------------


class SearchOverrides(BaseModel):
    """The search filters one query names, each optional.

    Every field defaults to `None`, which means "leave the saved preference
    alone": a query that says nothing about salary must not reset the salary
    floor the candidate saved.
    """

    included_roles: list[str] | None = None
    locations: list[str] | None = None
    remote_scope: RemoteScope | None = None
    eligibility_country: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    eligibility_policy: EligibilityPolicy | None = None
    include_worldwide_remote: bool | None = None
    seniority_levels: list[Seniority] | None = None
    technologies: list[str] | None = None
    employment_types: list[EmploymentType] | None = None
    industries: list[str] | None = None
    #: "Remote", "hybrid", "on-site" as the query stated them.
    workplace_types: list[RemoteType] | None = None


class SearchRequest(BaseModel):
    """Ask for a discovery cycle.

    `idempotency_key` is the run's identity: it is stored as `run_key`, which
    is unique, and a repeat with the same key joins the run that key already
    names rather than starting a second one.

    The `overrides` are this search's own filters — the fields the candidate
    named in the search box rather than their saved preferences. They replace
    those preferences for this cycle only; a query search never rewrites what
    is saved, and an omitted field leaves the saved preference in place. Parse
    the free text with `POST /search/parse` first, then send what it understood.
    """

    idempotency_key: str = Field(
        min_length=1,
        max_length=200,
        description="Stable id for this run; a repeat returns the same run.",
    )
    overrides: SearchOverrides = Field(default_factory=SearchOverrides)


class SearchRunResponse(BaseModel):
    """The run the request named, and whether this call started it."""

    run_id: str
    run_key: str
    status: str
    replayed: bool


class DiscoverySourceSummary(BaseModel):
    """One source's observed part in a run.

    Read from the run's own `source_health`, which is written from what the
    cycle saw rather than from what the deployment has configured. A source
    that answered with nothing is `ok` with a count of zero, and one that
    raised is `failed`: the two are different sentences and a run list that
    merged them would be lying about which.
    """

    name: str
    status: str
    fetched_count: int = 0


class DiscoveryRunPayload(BaseModel):
    """One run, with the progress a run list is for.

    The counters are the run's funnel, in the order a posting travels
    through it: fetched from the sources, discovered as postings, deduplicated,
    filtered out by the candidate's own rules, kept for scoring, and scored.
    `jobs_scored` is the one the `search_runs` row cannot hold - the schema has
    no column for it - so it is unknown for a run this process did not execute.

    `search_plan` is what the run searched with. It is `{}` on a run recorded
    before the column existed, which a reader states as "not recorded" rather
    than rendering as an empty search.
    """

    run_id: str
    run_key: str
    status: str
    in_progress: bool
    jobs_discovered: int
    jobs_deduplicated: int
    jobs_filtered_out: int
    jobs_scored: int | None
    #: The cap the cycle applied to the shortlist it scored.
    jobs_shortlisted: int | None = None
    #: What the sources handed back before normalization, and how many of
    #: those were unique and still live after every filter.
    jobs_fetched_raw: int | None = None
    jobs_unique_live: int | None = None
    #: Postings kept because their cross-currency salary floor could not be
    #: evaluated. Not rejections: they stay, and the number says the floor
    #: was not enforced.
    salary_unverified: int | None = None
    window_start: datetime | None = None
    window_end: datetime | None = None
    search_plan: dict[str, Any] = Field(default_factory=dict)
    sources: list[DiscoverySourceSummary] = Field(default_factory=list)
    created_at: datetime | None = None
    updated_at: datetime | None = None
    error: str | None = None


class DiscoveryRunListResponse(BaseModel):
    """The candidate's runs, newest first."""

    items: list[DiscoveryRunPayload] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# The runs this process is executing
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class _LiveRun:
    """One run's progress while this process holds it.

    The counters move as the pipeline publishes, which is what makes a run in
    flight report progress rather than only that it exists. `task` is the
    strong reference that keeps the run from being collected mid-flight.
    """

    candidate_id: CandidateId
    run_key: str
    status: str
    started_at: datetime
    updated_at: datetime
    jobs_discovered: int = 0
    jobs_deduplicated: int = 0
    jobs_filtered_out: int = 0
    jobs_scored: int = 0
    error: str | None = None
    #: False only once the run completed or failed, so a claimed run counts as
    #: in flight from the moment it is claimed - a second post with the same key
    #: must not get past the gap between the claim and the task.
    finished: bool = False
    task: asyncio.Task[DiscoverySummary | None] | None = None
    #: The query search's own filters, `{}` for a saved-preferences cycle.
    #: Carried on the run rather than re-read at execute time: what a cycle
    #: searches must be fixed when it is claimed, so a preference saved while
    #: the cycle is in flight cannot change what it is already searching for.
    overrides: dict[str, Any] = field(default_factory=dict)

    @property
    def in_progress(self) -> bool:
        return not self.finished

    def count(self, event_name: str, *, now: datetime) -> None:
        """Record one published event as progress."""
        if event_name == JOB_DISCOVERED:
            self.jobs_discovered += 1
        elif event_name == JOB_FILTERED:
            self.jobs_filtered_out += 1
        elif event_name == JOB_SCORED:
            self.jobs_scored += 1
        self.updated_at = now

    def completed(self, summary: DiscoverySummary, *, now: datetime) -> None:
        """Take the pipeline's own counters; they are what the row records."""
        self.status = STATUS_COMPLETED
        self.finished = True
        self.jobs_discovered = summary.discovered
        self.jobs_deduplicated = summary.duplicates
        self.jobs_filtered_out = summary.filtered_out
        self.jobs_scored = summary.scored
        self.updated_at = now

    def failed(self, detail: str, *, now: datetime) -> None:
        self.status = STATUS_FAILED
        self.finished = True
        self.error = detail
        self.updated_at = now


class _RunRegistry:
    """The runs this process is executing, keyed by candidate and run key."""

    def __init__(self) -> None:
        self._runs: dict[tuple[str, str], _LiveRun] = {}

    @staticmethod
    def _key(candidate_id: CandidateId, run_key: str) -> tuple[str, str]:
        return (str(candidate_id), run_key)

    def claim(
        self,
        candidate_id: CandidateId,
        run_key: str,
        *,
        now: datetime,
        overrides: dict[str, Any] | None = None,
    ) -> _LiveRun | None:
        """Reserve a run key for this process, or `None` when it is taken.

        The second of two concurrent posts with one key gets `None` and answers
        with the run already in flight, so the key decides the run rather than
        the database rejecting the second writer.
        """
        key = self._key(candidate_id, run_key)
        held = self._runs.get(key)
        # A completed run committed its row before publishing this status.
        # Another request may have read "no row" just before that commit, then
        # arrive here just after completion. Preserve the completed claim too.
        if held is not None and (held.in_progress or held.status == STATUS_COMPLETED):
            return None
        run = _LiveRun(
            candidate_id=candidate_id,
            run_key=run_key,
            status=STATUS_RUNNING,
            started_at=now,
            updated_at=now,
            overrides=dict(overrides or {}),
        )
        self._runs[key] = run
        self._evict()
        return run

    def get(self, candidate_id: CandidateId, run_key: str) -> _LiveRun | None:
        return self._runs.get(self._key(candidate_id, run_key))

    def count(self, run: _LiveRun, event_name: str, *, now: datetime) -> None:
        run.count(event_name, now=now)

    def live(self, candidate_id: CandidateId) -> tuple[_LiveRun, ...]:
        """Every run this process holds for the candidate, newest first."""
        held = [run for run in self._runs.values() if str(run.candidate_id) == str(candidate_id)]
        return tuple(sorted(held, key=lambda run: run.started_at, reverse=True))

    def _evict(self) -> None:
        """Drop the oldest finished runs past the cap; never a live one."""
        if len(self._runs) <= MAX_TRACKED_RUNS:
            return
        finished = sorted(
            (run for run in self._runs.values() if not run.in_progress),
            key=lambda run: run.updated_at,
        )
        for run in finished[: len(self._runs) - MAX_TRACKED_RUNS]:
            self._runs.pop(self._key(run.candidate_id, run.run_key), None)

    async def close_all(self) -> None:
        """Cancel every run still executing, on shutdown.

        A discovery run holds a database session, so one that outlived the
        process would hold a connection with it. Cancelling rolls the run's
        transaction back, which is the correct end for a cycle that never
        finished: it leaves no half-written run, exactly as the pipeline's own
        replay rule expects.
        """
        tasks = [
            task
            for run in self._runs.values()
            if run.in_progress and (task := run.task) is not None
        ]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(BaseException):
                await task
        self._runs.clear()


def _install_shutdown(app: FastAPI, registry: _RunRegistry) -> None:
    """Close the registry when the process does, alongside the browser runs.

    `app.py` closes `run_registry` from its lifespan and then awaits
    `app.state.shutdown`. That hook is the seam: it is already called on the
    teardown path, so wrapping it closes discovery runs in the same place
    rather than in a parallel teardown of this module's own.
    """
    if getattr(app.state, _SHUTDOWN_INSTALLED, False):
        return
    original = app.state.shutdown

    async def _shutdown() -> None:
        try:
            await registry.close_all()
        finally:
            await original()

    app.state.shutdown = _shutdown
    setattr(app.state, _SHUTDOWN_INSTALLED, True)


class _RunEventBus:
    """The process bus, plus a count of what this run published.

    Forwards first and counts second: a subscriber must see an event even if
    counting it fails, and the counters are progress reporting, never a gate on
    delivery.
    """

    def __init__(
        self,
        inner: EventBus,
        run: _LiveRun,
        registry: _RunRegistry,
        clock: Clock,
    ) -> None:
        self._inner = inner
        self._run = run
        self._registry = registry
        self._clock = clock

    async def publish(self, event: DomainEvent) -> None:
        await self._inner.publish(event)
        self._registry.count(self._run, event.name, now=self._clock.now())

    async def subscribe(
        self,
        *,
        candidate_id: CandidateId,
        event_names: Sequence[str] | None = None,
    ) -> AsyncIterator[DomainEvent]:
        async for event in self._inner.subscribe(
            candidate_id=candidate_id, event_names=event_names
        ):
            yield event


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _candidate(principal: Any) -> CandidateId:
    """The authenticated candidate, as the domain's id."""
    return CandidateId(str(principal.candidate_id))


def _repositories(uow: SqlAlchemyUnitOfWork) -> _RepositoryBag:
    """The active transaction's repositories, or a refusal naming the fault."""
    repositories = uow.repositories
    if repositories is None:
        raise PermanentError(
            "the Unit ofWork is not active",
            details={"uow_type": type(uow).__name__},
        )
    return repositories


async def _persisted_runs(
    uow: SqlAlchemyUnitOfWork,
    candidate_id: CandidateId,
    *,
    limit: int,
) -> tuple[SearchRunModel, ...]:
    """The candidate's recorded runs, newest first.

    Read through the request's own session because `SearchRunStore` exposes
    `find_run` and `insert_run` only - the write side of the port, with no
    listing on it. Widening the port with `list_runs` is the right home for
    this query; until then the read is scoped by the same `candidate_id` the
    repository uses, so no run can cross candidates on the way to a response.
    """
    result = await uow.session.execute(
        select(SearchRunModel)
        .where(SearchRunModel.candidate_id == str(candidate_id))
        .order_by(SearchRunModel.created_at.desc(), SearchRunModel.run_key)
        .limit(limit)
    )
    return tuple(result.scalars().all())


def _payload(
    *,
    run_key: str,
    status: str,
    in_progress: bool,
    discovered: int,
    deduplicated: int,
    filtered_out: int,
    scored: int | None,
    created_at: datetime | None,
    updated_at: datetime | None,
    error: str | None,
    record: SearchRunModel | None = None,
) -> DiscoveryRunPayload:
    """One payload, from the live counters and the row behind them.

    A run this process is executing has no row yet, so the recorded-only
    fields stay unknown rather than being filled with zeroes that would read
    as measurements.
    """
    recorded = _recorded(record) if record is not None else {}
    return DiscoveryRunPayload(
        run_id=run_key,
        run_key=run_key,
        status=status,
        in_progress=in_progress,
        jobs_discovered=discovered,
        jobs_deduplicated=deduplicated,
        jobs_filtered_out=filtered_out,
        jobs_scored=scored,
        created_at=created_at,
        updated_at=updated_at,
        error=error,
        **recorded,
    )


def _recorded(record: SearchRunModel) -> dict[str, Any]:
    """The fields only a stored run carries."""
    health = dict(record.source_health or {})
    return {
        "jobs_shortlisted": int(record.jobs_shortlisted),
        "jobs_fetched_raw": int(record.jobs_fetched_raw),
        "jobs_unique_live": int(record.jobs_unique_live),
        "salary_unverified": int(record.salary_unverified),
        "window_start": record.window_start,
        "window_end": record.window_end,
        "search_plan": dict(record.search_plan or {}),
        "sources": [
            DiscoverySourceSummary(
                name=str(name),
                status=str(details.get("last_fetch_status") or "unknown"),
                fetched_count=int(details.get("fetched_count") or 0),
            )
            for name, details in sorted(health.items())
        ],
    }


def _from_row(row: SearchRunModel, live: _LiveRun | None) -> DiscoveryRunPayload:
    """A recorded run. The row is the source of truth for what it recorded."""
    return _payload(
        run_key=row.run_key,
        status=row.status,
        in_progress=False,
        discovered=int(row.jobs_discovered),
        deduplicated=int(row.jobs_deduplicated),
        filtered_out=int(row.jobs_filtered_out),
        # The row has no scored column. A zero here would claim this run
        # scored nothing when it may have run in another process.
        scored=(live.jobs_scored if live is not None else None),
        created_at=cast(datetime, row.created_at),
        updated_at=cast(datetime, row.updated_at),
        error=row.error,
        record=row,
    )


def _from_live(run: _LiveRun) -> DiscoveryRunPayload:
    """A run this process is executing, which has no row to read yet."""
    return _payload(
        run_key=run.run_key,
        status=run.status,
        in_progress=run.in_progress,
        discovered=run.jobs_discovered,
        deduplicated=run.jobs_deduplicated,
        filtered_out=run.jobs_filtered_out,
        scored=run.jobs_scored,
        created_at=run.started_at,
        updated_at=run.updated_at,
        error=run.error,
    )


def _newest_first(items: list[DiscoveryRunPayload]) -> list[DiscoveryRunPayload]:
    """Newest first, with an undated run last rather than first."""

    def _key(item: DiscoveryRunPayload) -> datetime:
        return item.updated_at or item.created_at or datetime.min.replace(tzinfo=UTC)

    return sorted(items, key=_key, reverse=True)


# ---------------------------------------------------------------------------
# The background run
# ---------------------------------------------------------------------------


async def _recorded_row(
    uow_factory: Callable[[], SqlAlchemyUnitOfWork], run: _LiveRun
) -> dict[str, Any] | None:
    """The row for this run key, or `None` when this candidate has none."""
    async with uow_factory() as uow:
        found = await _repositories(uow).search_runs.find_run(
            candidate_id=run.candidate_id, run_key=run.run_key
        )
        await uow.commit()
    return dict(found) if found is not None else None


async def _execute_run(
    *,
    run: _LiveRun,
    uow_factory: Callable[[], SqlAlchemyUnitOfWork],
    sources: tuple[JobSource, ...],
    fx_provider: FXRateProvider,
    event_bus: EventBus,
    registry: _RunRegistry,
    scorer: JobScorer | None,
    settings: Settings,
    clock: Clock,
    ids: IdGenerator,
    trace_id: str | None,
) -> DiscoverySummary | None:
    """One discovery cycle, on its own transaction, for the duration of the run.

    The pipeline never commits: its stores stage and flush, so the commit and
    the rollback that guards it belong to whoever owns the transaction - here,
    the task. Exiting without committing leaves no half-written run, which is
    what makes retrying the same run key safe.
    """
    try:
        async with uow_factory() as uow:
            repositories = _repositories(uow)
            stored = await repositories.settings.get(run.candidate_id)
            preferences = stored[0] if stored is not None else SearchPreferences.defaults()
            if run.overrides:
                # The query's own filters, for this cycle only. `replace`
                # rather than a mutation, so the saved object is untouched
                # and `__post_init__` re-normalises the result - an override
                # that contradicts the domain's rules is a 422 on the way
                # in, not an invalid preference on the way out.
                preferences = dataclasses.replace(preferences, **run.overrides)
            liveness = (
                HttpLivenessProbe(
                    timeout_seconds=settings.discovery.liveness_timeout_seconds,
                    max_retries=settings.discovery.liveness_max_retries,
                )
                if settings.discovery.liveness_enabled
                else None
            )
            summary = await DiscoverJobsUseCase(
                sources=guard_sources(
                    sources, EffectiveCapabilityResolver(uow_factory, str(run.candidate_id))
                ),
                fx_provider=fx_provider,
                event_bus=_RunEventBus(event_bus, run, registry, clock),
                search_run_store=repositories.search_runs,
                search_matrix_store=repositories.search_matrix,
                job_store=repositories.job_store,
                clock=clock,
                id_generator=ids,
                scorer=scorer,
                liveness=liveness,
                carry=repositories.search_runs,
                # The analyses this cycle produces are written by the
                # pipeline itself, in the same transaction that just saved
                # the postings they describe: a separate write would
                # reference a job row this transaction has not committed.
                match_store=repositories.job_matches,
                sponsorship_signals_enabled=settings.discovery.sponsorship_signals_enabled,
            ).execute(
                candidate_id=run.candidate_id,
                preferences=preferences,
                run_key=run.run_key,
                trace_id=trace_id,
            )
            await uow.commit()
    except PermanentError as exc:
        # `run_key` is unique, so a writer in another process can win the race
        # this one started. The row decides whether the run happened; the
        # exception is only how this process learns it lost. A lost race
        # always leaves a row behind, so a permanent refusal with no row is
        # the pipeline itself refusing mid-cycle - report that as the failure
        # it is, rather than blaming the recording step for it.
        recorded = await _recorded_row(uow_factory, run)
        if recorded is not None:
            run.completed(
                DiscoverySummary.from_run_row(recorded, candidate_id=run.candidate_id),
                now=clock.now(),
            )
            return None
        _mark_failed(run, "the run failed", clock=clock, failure=type(exc).__name__)
        return None
    except Exception as exc:
        _mark_failed(run, "the run failed", clock=clock, failure=type(exc).__name__)
        return None
    run.completed(summary, now=clock.now())
    # The sponsorship tiers the cycle read, emitted here rather than inside
    # the use case: the application layer may not import the metrics
    # module, and the counts travel on the summary.
    policy = preferences.sponsorship_policy.value
    for tier, count in summary.sponsorship_tiers.items():
        SPONSORSHIP_SIGNALS.labels(tier=tier, policy=policy).inc(count)
    return summary


def _mark_failed(run: _LiveRun, detail: str, *, clock: Clock, failure: str = "") -> None:
    """Record the failure and report it by type only.

    A run fails because a source or a store refused; an exception message can
    carry a posting's text or a payload, and this process writes neither to a
    response nor to a log line (spec §8). The run key and the exception's type
    are what correlate a failure to a log line.
    """
    run.failed(detail, now=clock.now())
    logger.warning(
        "discovery run did not complete: %s",
        failure or detail,
        extra={"run_key": run.run_key, "candidate_id": str(run.candidate_id)},
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.post(
    "/search",
    response_model=SearchRunResponse,
    status_code=202,
    summary="Start a discovery run",
)
# The spec §73 path for the same act, and the one the OpenAPI contract test
# requires. `/search` is what the frontend calls, so it is the primary
# declaration; this is the alias, over the same handler, so the two paths can
# never disagree about the run they name.
@router.post(
    "/discovery/run",
    response_model=SearchRunResponse,
    status_code=202,
    summary="Start a discovery run (spec §73 path)",
)
async def start_search(
    body: SearchRequest,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    task_uow: Callable[[], SqlAlchemyUnitOfWork] = Depends_task_uow,
    events: EventBus = Depends_event_bus,
    sources: tuple[JobSource, ...] = Depends_sources,
    fx_provider: FXRateProvider = Depends_fx_provider,
    scorer: JobScorer | None = Depends_scorer,
    registry: _RunRegistry = Depends_run_registry,
    clock: Clock = Depends_clock,
    ids: IdGenerator = Depends_ids,
) -> SearchRunResponse:
    """Start one discovery cycle and answer with its run id.

    Missing source configuration or a disabled Search connection returns a
    setup blocker before a task is claimed. Accepted work returns 202 and its
    result arrives over SSE. Three accepted answers, one run:

    * a key with no row and no run in flight starts a cycle on a background
      task and this call returns `replayed: false`;
    * a key with a row replays the recorded outcome, searches nothing and
      returns `replayed: true`;
    * a key a run in this process already holds joins that run, also
      `replayed: true`, and never starts a second cycle.

    The candidate's saved preferences are the run's configuration; a cycle is
    never parameterised per request, so a retry cannot search for something
    other than what the first call searched for.
    """
    candidate_id = _candidate(principal)
    run_key = body.idempotency_key.strip()
    if not run_key:
        raise PermanentError(
            "an idempotency_key is required",
            details={"idempotency_key": body.idempotency_key},
        )
    async with uow:
        recorded = await _repositories(uow).search_runs.find_run(
            candidate_id=candidate_id, run_key=run_key
        )
        await uow.commit()
    if recorded is not None:
        return SearchRunResponse(
            run_id=run_key,
            run_key=run_key,
            status=str(recorded["status"]),
            replayed=True,
        )
    from app.interfaces.api.provider_registry import provider_availability

    decision = await provider_availability(
        request, str(candidate_id), task_uow, sources=sources
    ).for_tool("search_jobs")
    if not decision.authorized:
        raise CapabilityUnavailableError(
            decision.reason or "POLICY_BLOCK",
            {
                "USER_DISABLED": "Enable Search in Connections",
                "PROVIDER_DISABLED": "Enable a search provider in Connections",
                "SCOPE_RESTRICTED": "Allow Search jobs in Connections provider settings",
                "PROVIDER_UNHEALTHY": "Search provider unavailable. Check Connections and retry.",
            }.get(
                decision.reason or "",
                (
                    "No job source configured. Ask the server administrator "
                    "to configure an approved source."
                ),
            ),
        )
    run = registry.claim(
        candidate_id,
        run_key,
        now=clock.now(),
        overrides=body.overrides.model_dump(exclude_none=True),
    )
    if run is None:
        held = registry.get(candidate_id, run_key)
        return SearchRunResponse(
            run_id=run_key,
            run_key=run_key,
            status=(held.status if held is not None else STATUS_RUNNING),
            replayed=True,
        )
    # No await between creating the task and holding it: the reference is what
    # keeps the run alive, and it must be in place before the task can run.
    run.task = asyncio.create_task(
        _execute_run(
            run=run,
            uow_factory=task_uow,
            sources=sources,
            fx_provider=fx_provider,
            event_bus=events,
            registry=registry,
            scorer=scorer,
            settings=request.app.state.settings,
            clock=clock,
            ids=ids,
            trace_id=getattr(request.state, "trace_id", None),
        ),
        name=f"discovery:{run_key}",
    )
    return SearchRunResponse(
        run_id=run_key,
        run_key=run_key,
        status=STATUS_RUNNING,
        replayed=False,
    )


class SearchParseRequest(BaseModel):
    """What the candidate typed into the search box."""

    query: str = Field(min_length=1, max_length=500)


class ParsedSearchResponse(BaseModel):
    """What the model understood, as overrides `POST /search` accepts.

    `understood` is false when the model named nothing the search can use —
    a greeting, a question about the tool, a refusal. It is the box's cue
    to say so and to keep whatever the candidate had already typed in the
    fields, rather than to run an empty search and look broken.
    """

    query: str
    understood: bool
    overrides: SearchOverrides
    summary: str = ""


def _bounded_terms(values: object, *, cap: int = 24, length: int = 80) -> list[str]:
    """Bounded, de-duplicated, non-blank terms — the model's output clamped."""
    if not isinstance(values, list):
        return []
    seen: set[str] = set()
    terms: list[str] = []
    for value in values:
        if not isinstance(value, str):
            continue
        term = value.strip()[:length]
        if not term:
            continue
        key = term.casefold()
        if key in seen:
            continue
        seen.add(key)
        terms.append(term)
        if len(terms) >= cap:
            break
    return terms


def _accepted_members(values: object, enum: Any) -> list[Any]:
    """Members of `enum` the model named, in the enum's own vocabulary.

    Anything outside it is dropped rather than rejected: a model's stray
    "MANAGER" is a term to ignore, not a reason to fail a search the
    candidate asked for.
    """
    if not isinstance(values, list):
        return []
    allowed = {member.name: member for member in enum if member.name != "UNKNOWN"}
    accepted: list[Any] = []
    for value in values:
        member = allowed.get(str(value).strip().upper())
        if member is not None and member not in accepted:
            accepted.append(member)
    return accepted


@router.post(
    "/search/parse",
    response_model=ParsedSearchResponse,
    summary="Understand one free-text search query",
)
async def parse_search(
    body: SearchParseRequest,
    request: Request,
    principal: Any = Depends_principal,  # noqa: ARG001 - the parse is not candidate-scoped
) -> ParsedSearchResponse:
    """Read one free-text query into the filters it names.

    The model's answer is clamped the way the search assistant's proposals
    are: bounded, de-duplicated terms, and only the enums' own members.
    A call that fails — no gateway, no key, a model that answers with
    nothing usable — answers `understood: false` instead of failing the
    search: the box still knows what the candidate typed, which is more
    than enough to run the search they asked for.
    """
    llm = getattr(request.app.state, "llm", None)
    if llm is None:
        return ParsedSearchResponse(query=body.query, understood=False, overrides=SearchOverrides())
    try:
        from app.prompts.registry import get_prompt

        prompt = get_prompt("search_query")
        response = await llm.complete_structured(
            LLMRequest(
                purpose="job_matching",
                messages=[
                    LLMMessage(role="system", content=prompt.content),
                    LLMMessage(role="user", content=body.query.strip()),
                ],
                prompt_version=prompt.version_label,
            ),
            prompt.output_schema,
        )
    except Exception:
        return ParsedSearchResponse(query=body.query, understood=False, overrides=SearchOverrides())

    parsed = response.parsed if isinstance(response.parsed, dict) else {}
    roles = _bounded_terms(parsed.get("roles"))
    locations = [
        term
        for term in _bounded_terms(parsed.get("locations"))
        if term.casefold() not in {"worldwide", "global", "anywhere"}
    ]
    residence = parsed.get("eligibility_country")
    residence = residence if isinstance(residence, str) and residence in ISO_COUNTRIES else None
    worldwide = parsed.get("include_worldwide_remote")
    worldwide = worldwide if isinstance(worldwide, bool) else None
    scope = parsed.get("remote_scope")
    scope = (
        scope if isinstance(scope, str) and scope in {item.value for item in RemoteScope} else None
    )
    technologies = _bounded_terms(parsed.get("technologies"))
    workplace_types = _accepted_members(parsed.get("workplace_types"), RemoteType)
    seniority = _accepted_members(parsed.get("seniority_levels"), Seniority)
    employment = _accepted_members(
        [item.lower() for item in parsed.get("employment_types", []) if isinstance(item, str)]
        if isinstance(parsed.get("employment_types"), list)
        else [],
        EmploymentType,
    )
    overrides = SearchOverrides(
        eligibility_country=residence,
        include_worldwide_remote=worldwide,
        remote_scope=scope,
        included_roles=roles or None,
        locations=locations or None,
        workplace_types=workplace_types or None,
        seniority_levels=seniority or None,
        technologies=technologies or None,
        employment_types=employment or None,
    )
    understood = any(
        (
            roles,
            locations,
            technologies,
            workplace_types,
            seniority,
            employment,
            residence,
            worldwide is not None,
            scope,
        )
    )
    return ParsedSearchResponse(
        query=body.query,
        understood=bool(understood),
        overrides=overrides,
        summary=_override_summary(overrides),
    )


def _override_summary(overrides: SearchOverrides) -> str:
    """The parse in the candidate's own words: what the search will do."""
    parts: list[str] = []
    if overrides.included_roles:
        parts.append(" or ".join(overrides.included_roles[:3]))
    if overrides.workplace_types:
        parts.append(" or ".join(item.value.capitalize() for item in overrides.workplace_types[:3]))
    if overrides.seniority_levels:
        levels = " or ".join(item.value.capitalize() for item in overrides.seniority_levels[:3])
        parts.append(levels)
    if overrides.locations:
        parts.append("in " + " or ".join(overrides.locations[:3]))
    if overrides.employment_types:
        parts.append(", ".join(item.value.capitalize() for item in overrides.employment_types[:3]))
    if overrides.eligibility_country:
        parts.append(f"resident in {overrides.eligibility_country}")
    if overrides.include_worldwide_remote is not None:
        parts.append(
            "include worldwide remote"
            if overrides.include_worldwide_remote
            else "exclude worldwide remote"
        )
    return " · ".join(parts)


@router.get(
    "/discovery/runs",
    response_model=DiscoveryRunListResponse,
    summary="The candidate's discovery runs",
)
async def list_runs(
    *,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    registry: _RunRegistry = Depends_run_registry,
    limit: int = DEFAULT_PAGE_SIZE,
) -> DiscoveryRunListResponse:
    """Every run this candidate has started, newest first.

    Recorded runs and runs this process is still executing are one list: a
    cycle writes its row when it finishes, so without the live half a run in
    flight would be invisible for exactly as long as it is interesting.
    """
    candidate_id = _candidate(principal)
    async with uow:
        rows = await _persisted_runs(uow, candidate_id, limit=limit)
        await uow.commit()
    items: list[DiscoveryRunPayload] = []
    recorded: set[str] = set()
    for row in rows:
        recorded.add(row.run_key)
        items.append(_from_row(row, registry.get(candidate_id, row.run_key)))
    for run in registry.live(candidate_id):
        if run.run_key not in recorded:
            items.append(_from_live(run))
    return DiscoveryRunListResponse(items=_newest_first(items)[:limit])


__all__ = [
    "Depends_clock",
    "Depends_event_bus",
    "Depends_fx_provider",
    "Depends_ids",
    "Depends_run_registry",
    "Depends_scorer",
    "Depends_sources",
    "Depends_task_uow",
    "Depends_uow",
    "DiscoveryRunListResponse",
    "DiscoveryRunPayload",
    "SearchRequest",
    "SearchRunResponse",
    "get_clock",
    "get_event_bus",
    "get_fx_provider",
    "get_ids",
    "get_run_registry",
    "get_scorer",
    "get_sources",
    "get_task_uow",
    "get_uow",
    "router",
]
