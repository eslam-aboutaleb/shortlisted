"""The discovery task (spec §14, §46, §72).

One Celery task, one cycle. It opens a transaction, calls
`DiscoverJobsUseCase` — the same use case `POST /api/search` calls — commits,
and translates the outcome into `workflow_runs.status`. There is no pipeline
stage here: a stage added to this module would be a stage the API does not run,
which is the duplication the brief forbids.

**The request survives the wire.** A Celery argument is JSON, so the request is a
dataclass with an explicit `to_payload`/`from_payload` pair and the task refuses
a payload it cannot read. Passing a `SearchPreferences` object straight through
would work in eager mode and fail on a real broker, which is the failure eager
tests cannot see.

**Retries are the taxonomy's, not a guess.** `checkpoints.decide_retry` reads
`app.domain.common.errors` — `TransientError` retries with exponential backoff,
`PermanentError`, `NeedsUserActionError` and `BlockedError` never do, an
unclassified failure is retried once. Every attempt is recorded on the run with
its attempt number and its delay, so "it retried" is a fact in the log rather
than an inference.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from app.application.connections.effective import EffectiveCapabilityResolver, guard_sources
from app.application.job.discovery import DiscoverJobsUseCase
from app.application.llm_scope import budgeted_worker
from app.config.settings import Settings
from app.domain.common.clock import Clock, IdGenerator
from app.domain.common.errors import PermanentError
from app.domain.common.ids import DEFAULT_CANDIDATE_ID, CandidateId
from app.domain.job_search.preferences import SearchPreferences
from app.domain.ports import EventBus, FXRateProvider, JobSource
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.observability.metrics import SPONSORSHIP_SIGNALS
from app.infrastructure.queue.celery_app import celery_app
from app.infrastructure.sources.liveness import HttpLivenessProbe
from app.workers.checkpoints import (
    STATUS_SUCCEEDED,
    WorkflowRunWriter,
    record_failure,
)
from app.workers.names import DISCOVERY_BEAT_TASK, DISCOVERY_QUEUE, DISCOVERY_TASK
from app.workers.runtime import WorkerRuntime, get_runtime

TASK_NAME = DISCOVERY_TASK

#: The task Celery beat fires on the configured cron. It enqueues one
#: `TASK_NAME` delivery per candidate and does no discovery itself, so a slow
#: cycle never blocks the next tick.
BEAT_TASK = DISCOVERY_BEAT_TASK

#: The queue `celery_app.task_routes` sends this task to.
QUEUE = DISCOVERY_QUEUE

#: Beat stamps this run key per minute, so two ticks in one minute join the same
#: run instead of starting two cycles. Minute resolution rather than second,
#: because a cron field finer than a minute is not expressible in
#: `QueueSettings.discovery_cron` and a key nobody can reproduce is a key
#: nobody can debug.
_RUN_KEY_MINUTES: int = 1


@dataclass(frozen=True, slots=True)
class DiscoveryRequest:
    """What one discovery cycle needs.

    `preferences` is the JSON form of `SearchPreferences` when the caller pinned
    them. `None` means "whatever the candidate saved", which is the API's own
    rule: a cycle is never parameterised per request, so a retry cannot search
    for something other than what the first call searched for.
    """

    candidate_id: CandidateId
    run_key: str
    preferences: dict[str, Any] | None = None
    trace_id: str | None = None

    def to_payload(self) -> dict[str, Any]:
        """The JSON body this task accepts back."""
        return {
            "candidate_id": str(self.candidate_id),
            "run_key": self.run_key,
            "preferences": self.preferences,
            "trace_id": self.trace_id,
        }

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> DiscoveryRequest:
        """Read a task argument. Raises rather than defaulting a missing key."""
        try:
            preferences = payload.get("preferences")
            return cls(
                candidate_id=CandidateId(str(payload["candidate_id"])),
                run_key=str(payload["run_key"]),
                preferences=dict(preferences) if isinstance(preferences, Mapping) else None,
                trace_id=(str(payload["trace_id"]) if payload.get("trace_id") else None),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"unusable discovery task payload: {exc}") from exc


@dataclass(frozen=True, slots=True)
class DiscoveryResult:
    """The cycle's recorded outcome, as the task reports it."""

    run_key: str
    raw: int
    discovered: int
    duplicates: int
    filtered_out: int
    shortlisted: int
    scored: int
    replayed: bool = False
    workflow_run_id: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_payload(self) -> dict[str, Any]:
        """The JSON body of a completed task."""
        return {
            "run_key": self.run_key,
            "raw": self.raw,
            "discovered": self.discovered,
            "duplicates": self.duplicates,
            "filtered_out": self.filtered_out,
            "shortlisted": self.shortlisted,
            "scored": self.scored,
            "replayed": self.replayed,
            "workflow_run_id": self.workflow_run_id,
            **self.extra,
        }


@dataclass(frozen=True, slots=True)
class DiscoveryDeps:
    """The collaborators the task uses, injected so a test drives the real use case."""

    uow_factory: Callable[[], SqlAlchemyUnitOfWork]
    run_writer: Callable[[SqlAlchemyUnitOfWork], WorkflowRunWriter]
    sources: tuple[JobSource, ...]
    fx_provider: FXRateProvider
    events: EventBus
    settings: Settings
    clock: Clock
    ids: IdGenerator
    scorer: Any | None = None

    @classmethod
    def of(cls, runtime: WorkerRuntime) -> DiscoveryDeps:
        """The production wiring, from the worker runtime."""
        return cls(
            uow_factory=runtime.uow_factory,
            run_writer=runtime.run_writer,
            sources=runtime.sources,
            fx_provider=runtime.fx_provider,
            events=runtime.events,
            settings=runtime.settings,
            clock=runtime.clock,
            ids=runtime.ids,
            scorer=runtime.scorer,
        )

    @property
    def max_attempts(self) -> int:
        """How many deliveries this task gets."""
        return self.settings.applications.max_retries + 1


@budgeted_worker
async def discover(
    request: DiscoveryRequest,
    deps: DiscoveryDeps,
    *,
    run_id: str,
) -> DiscoveryResult:
    """Run one discovery cycle and record it.

    The use case stages and flushes; the commit and the rollback that guards it
    belong to whoever owns the transaction, which is this function. Leaving
    without committing leaves no half-written run, which is what makes retrying
    the same `run_key` safe.
    """
    preferences = await _preferences(request, deps)
    async with deps.uow_factory() as uow:
        repositories = uow.repositories
        if repositories is None:
            raise PermanentError("the UnitOfWork is not active")
        liveness = (
            HttpLivenessProbe(
                timeout_seconds=deps.settings.discovery.liveness_timeout_seconds,
                max_retries=deps.settings.discovery.liveness_max_retries,
            )
            if deps.settings.discovery.liveness_enabled
            else None
        )
        summary = await DiscoverJobsUseCase(
            sources=guard_sources(
                deps.sources,
                EffectiveCapabilityResolver(deps.uow_factory, str(request.candidate_id)),
            ),
            fx_provider=deps.fx_provider,
            event_bus=deps.events,
            search_run_store=repositories.search_runs,
            search_matrix_store=repositories.search_matrix,
            job_store=repositories.job_store,
            clock=deps.clock,
            id_generator=deps.ids,
            scorer=deps.scorer,
            liveness=liveness,
            carry=repositories.search_runs,
            match_store=repositories.job_matches,
            sponsorship_signals_enabled=deps.settings.discovery.sponsorship_signals_enabled,
        ).execute(
            candidate_id=request.candidate_id,
            preferences=preferences,
            run_key=request.run_key,
            trace_id=request.trace_id,
        )
        await uow.commit()
    # The sponsorship tiers the cycle read, emitted here rather than
    # inside the use case: the application layer may not import the
    # metrics module, and the counts travel on the summary.
    policy = preferences.sponsorship_policy.value
    for tier, count in summary.sponsorship_tiers.items():
        SPONSORSHIP_SIGNALS.labels(tier=tier, policy=policy).inc(count)
    return DiscoveryResult(
        run_key=summary.run_key,
        raw=summary.raw,
        discovered=summary.discovered,
        duplicates=summary.duplicates,
        filtered_out=summary.filtered_out,
        shortlisted=summary.shortlisted,
        scored=summary.scored,
        replayed=summary.replayed,
        workflow_run_id=run_id,
    )


async def _preferences(request: DiscoveryRequest, deps: DiscoveryDeps) -> SearchPreferences:
    """The pinned preferences, or the candidate's saved ones."""
    if request.preferences is not None:
        return SearchPreferences.from_dict(request.preferences)
    async with deps.uow_factory() as uow:
        repositories = uow.repositories
        if repositories is None:
            raise PermanentError("the UnitOfWork is not active")
        stored = await repositories.settings.get(request.candidate_id)
        await uow.commit()
    return stored[0] if stored is not None else SearchPreferences.defaults()


async def execute(
    request: DiscoveryRequest,
    deps: DiscoveryDeps,
    *,
    attempt: int,
    task: Any | None = None,
) -> DiscoveryResult:
    """One delivery of the task, with the run bookkeeping around it.

    `task` is the bound Celery task, so a retry is raised the way Celery expects
    and `None` in a direct call, where there is nothing to retry onto. The run
    row is committed before the work begins, which is what leaves a recoverable
    trace when the worker dies mid-cycle.
    """
    async with deps.uow_factory() as uow:
        run = await deps.run_writer(uow).open(
            candidate_id=request.candidate_id,
            kind="discovery",
            celery_task_id=getattr(getattr(task, "request", None), "id", None),
        )
        await uow.commit()
    try:
        async with deps.uow_factory() as uow:
            result = await discover(request, deps, run_id=run.id)
            await deps.run_writer(uow).event(run.id, "worker.result", payload=result.to_payload())
            await uow.commit()
        async with deps.uow_factory() as uow:
            await deps.run_writer(uow).attempt(
                run.id, attempt=attempt, retry=False, error_code=None
            )
            await deps.run_writer(uow).finish(
                run.id,
                status=STATUS_SUCCEEDED,
                payload={
                    "run_key": result.run_key,
                    "shortlisted": result.shortlisted,
                    "replayed": result.replayed,
                },
            )
            await uow.commit()
        return result
    except Exception as error:
        async with deps.uow_factory() as uow:
            decision = await record_failure(
                deps.run_writer(uow),
                run_id=run.id,
                attempt=attempt,
                error=error,
                max_attempts=deps.max_attempts,
            )
            await uow.commit()
        if decision.retry and task is not None:
            raise task.retry(exc=error, countdown=decision.countdown) from error
        raise


def _run_discovery(self: Any, payload: Mapping[str, Any]) -> dict[str, Any]:
    """The Celery entry point. Registered on the `discovery` queue by name."""
    return asyncio.run(
        execute(
            DiscoveryRequest.from_payload(payload),
            DiscoveryDeps.of(get_runtime()),
            attempt=int(getattr(self.request, "retries", 0)) + 1,
            task=self,
        )
    ).to_payload()


@runtime_checkable
class DiscoveryTask(Protocol):
    """The Celery task handle for one discovery delivery.

    Declared rather than annotated `Any` so the eager path (`apply`), the real
    path (`apply_async`) and the routing table's `name` are all checked.
    """

    name: str

    def __call__(self, *args: Any, **kwargs: Any) -> Any: ...

    def apply(self, args: Any = None, **kwargs: Any) -> Any: ...

    def apply_async(self, kwargs: Any = None, **options: Any) -> Any: ...


#: The Celery task object. Typed through `DiscoveryTask` because
#: `celery_app.task` is untyped and `mypy --strict` refuses an untyped decorator.
run_discovery: DiscoveryTask = celery_app.task(bind=True, name=TASK_NAME, ignore_result=False)(
    _run_discovery
)


__all__ = [
    "BEAT_TASK",
    "QUEUE",
    "TASK_NAME",
    "DiscoveryDeps",
    "DiscoveryRequest",
    "DiscoveryResult",
    "DiscoveryTask",
    "ScheduleDeps",
    "discover",
    "execute",
    "local_candidate",
    "run_discovery",
    "schedule",
    "scheduled_discovery",
    "scheduled_run_key",
]


# ---------------------------------------------------------------------------
# The scheduled tick
# ---------------------------------------------------------------------------


#: Who a tick runs for, when the host process supplied no other answer.
CandidateResolver = Callable[[], Awaitable[tuple[CandidateId, ...]]]


async def local_candidate() -> tuple[CandidateId, ...]:
    """The one candidate this installation has.

    `LocalSingleUserAuth` and `DEFAULT_CANDIDATE_ID` are the same decision taken
    twice, and this is the third time: a tick reads no table to find out who it
    is for. A host that serves more than one candidate passes a resolver.
    """
    return (DEFAULT_CANDIDATE_ID,)


@dataclass(frozen=True, slots=True)
class ScheduleDeps:
    """What a beat tick needs: who to run for, and a way to enqueue."""

    enqueue: Callable[[DiscoveryRequest], str]
    clock: Clock
    candidates: CandidateResolver = local_candidate

    @classmethod
    def of(cls, runtime: WorkerRuntime) -> ScheduleDeps:
        """The production wiring, from the worker runtime."""
        return cls(enqueue=_enqueue, clock=runtime.clock)


def _enqueue(request: DiscoveryRequest) -> str:
    """Publish one discovery delivery and return its task id."""
    result = run_discovery.apply_async(kwargs={"payload": request.to_payload()})
    return str(result.id)


def scheduled_run_key(clock: Clock) -> str:
    """The run key this tick's cycles share."""
    now = clock.now()
    minute = now.replace(second=0, microsecond=0)
    return f"scheduled-{minute.isoformat()}"


async def schedule(
    deps: ScheduleDeps,
    *,
    candidate_ids: Sequence[CandidateId] | None = None,
) -> dict[str, Any]:
    """Enqueue one discovery cycle per candidate, for this tick.

    `candidate_ids` narrows the tick, which is what a manual "re-run now" needs.
    `None` means "whoever this installation serves", which the resolver answers.
    """
    run_key = scheduled_run_key(deps.clock)
    targets = tuple(candidate_ids) if candidate_ids is not None else await deps.candidates()
    enqueued = [deps.enqueue(DiscoveryRequest(candidate_id=c, run_key=run_key)) for c in targets]
    return {
        "run_key": run_key,
        "candidates": [str(candidate) for candidate in targets],
        "task_ids": enqueued,
    }


def _scheduled_discovery(_self: Any, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The beat entry point. Fires on `QueueSettings.discovery_cron`."""
    requested = (payload or {}).get("candidate_ids")
    return asyncio.run(
        schedule(
            ScheduleDeps.of(get_runtime()),
            candidate_ids=(
                tuple(CandidateId(str(item)) for item in requested) if requested else None
            ),
        )
    )


#: The beat task object. Typed by hand because `celery_app.task` is untyped and
#: `mypy --strict` refuses an untyped decorator.
scheduled_discovery: Callable[..., dict[str, Any]] = celery_app.task(
    bind=True, name=BEAT_TASK, ignore_result=False
)(_scheduled_discovery)
