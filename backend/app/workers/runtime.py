"""The worker process's composition root.

The API composes its dependencies in `interfaces/api/app.py`; a worker has no
request to hang them off, so it composes them here. Nothing in this module
executes at import time: `get_runtime()` is called from inside a task body and
every adapter is constructed then. That is what keeps a worker module importable
with no broker and no Redis running, which CI relies on.

The wiring is not re-invented. Where a builder exists in the tree it is imported
from the module that owns it; where the API keeps a builder private to a router,
this module calls that builder rather than copying it. Two composition roots in
two processes is unavoidable — a `Request` does not cross a queue — but two
*implementations* of the same wiring would be a defect.

Explicit source, FX and scoring adapters take precedence. If they are omitted,
the worker builds the same sources as the API — its configured Greenhouse boards
plus the opt-in SerpAPI source — the configured FX provider, and a scorer when
an LLM key is present and `APP_SCORING__ENABLED` is on. With no configured source
it still records an empty cycle; it does not reach for an unconfigured site.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import urlparse

from app.config.settings import Settings, get_settings
from app.domain.common.clock import Clock, IdGenerator, SystemClock, UuidGenerator
from app.domain.common.errors import PermanentError
from app.domain.common.ids import DEFAULT_CANDIDATE_ID
from app.domain.job.events import JobScorer
from app.domain.job.job import Job
from app.domain.ports import EventBus, FXRateProvider, JobSource, LLMProvider
from app.infrastructure.db.mappers.job import record_to_job
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.events.bus import InProcessEventBus
from app.workers.checkpoints import SqlWorkflowRunStore, WorkflowRunWriter
from app.workers.limits import (
    BrowserSessionLimiter,
    DailyApplicationQuota,
    HostRateLimiter,
    LimitPolicy,
    RedisCounterStore,
)

_lock = threading.Lock()
_runtime: WorkerRuntime | None = None


@dataclass(frozen=True, slots=True)
class WorkerRuntime:
    """Everything a worker task may use, already wired."""

    settings: Settings
    uow_factory: Callable[[], SqlAlchemyUnitOfWork]
    clock: Clock
    ids: IdGenerator
    events: EventBus
    sources: tuple[JobSource, ...]
    fx_provider: FXRateProvider
    scorer: JobScorer | None
    counters: RedisCounterStore
    policy: LimitPolicy
    llm: LLMProvider | None = None

    def run_writer(self, uow: SqlAlchemyUnitOfWork) -> WorkflowRunWriter:
        """The run log bound to one transaction.

        Built here rather than in a task so the checkpoint store is the browser
        layer's SQL implementation and never a worker's private mapping.
        """
        from app.infrastructure.browser.checkpoint_store import SqlSessionCheckpointStore

        return SqlWorkflowRunStore(
            uow.session,
            checkpoints=SqlSessionCheckpointStore(uow.session),
            clock=self.clock,
        )

    def browser_limiter(self) -> BrowserSessionLimiter:
        """The browser-session semaphore."""
        return BrowserSessionLimiter(self.counters, policy=self.policy, clock=self.clock)

    def daily_quota(self) -> DailyApplicationQuota:
        """The daily application quota."""
        return DailyApplicationQuota(self.counters, policy=self.policy, clock=self.clock)

    def host_limiter(self) -> HostRateLimiter:
        """The per-host pacing."""
        return HostRateLimiter(self.counters, policy=self.policy, clock=self.clock)

    async def open_counters(self) -> None:
        """Connect the Redis-backed counters."""
        await self.counters.open()

    @property
    def max_attempts(self) -> int:
        """How many deliveries a task gets, from `ApplicationSettings.max_retries`."""
        return self.settings.applications.max_retries + 1


def build_runtime(
    settings: Settings | None = None,
    *,
    sources: tuple[JobSource, ...] | None = None,
    fx_provider: FXRateProvider | None = None,
    scorer: JobScorer | None = None,
    events: EventBus | None = None,
    llm: LLMProvider | None = None,
) -> WorkerRuntime:
    """Wire the worker from injected adapters or the deployment's providers.

    The API process already composes its configured sources: the Greenhouse
    boards the deployment names plus the opt-in SerpAPI source, through
    `build_configured_sources`. The worker used by Celery Beat must make the
    same choice: otherwise a scheduled discovery task can report success while
    searching zero sources. Explicit adapter arguments still take precedence,
    which keeps host deployments and tests in control of their providers.

    `APP_FX__ENABLED` is off by default, so a worker that the operator has not
    switched on builds no rate provider and uses `UnavailableFXRateProvider`
    instead — every cross-currency salary floor compares as `SALARY_UNKNOWN`
    rather than against a rate no one asked a third party for. `APP_SCORING__ENABLED`
    decides whether the pipeline scores what it discovers.
    """
    resolved = settings or get_settings()
    if sources is None:
        from app.infrastructure.composition import build_configured_sources, build_source_registry

        source_registry = build_source_registry(
            resolved,
            job_sources=build_configured_sources(resolved),
        )
        sources = tuple(source_registry.job_sources())
    if fx_provider is None:
        from app.infrastructure.composition import build_fx_provider

        fx_provider = build_fx_provider(resolved)
    if scorer is None and (resolved.llm.api_key.strip() or resolved.llm.gateway_mode == "codex"):
        from app.infrastructure.composition import build_embeddings, build_job_scorer
        from app.infrastructure.llm.gateway import build_llm_gateway

        scorer = build_job_scorer(
            resolved,
            llm=build_llm_gateway(resolved),
            embeddings=build_embeddings(resolved),
            uow_factory=SqlAlchemyUnitOfWork,
            candidate_id=DEFAULT_CANDIDATE_ID,
            clock=SystemClock(),
        )
    return WorkerRuntime(
        settings=resolved,
        uow_factory=SqlAlchemyUnitOfWork,
        clock=SystemClock(),
        ids=UuidGenerator(),
        events=events or InProcessEventBus(),
        sources=sources,
        fx_provider=fx_provider or UnavailableFXRateProvider(),
        scorer=scorer,
        counters=RedisCounterStore(resolved.redis.url),
        policy=LimitPolicy.from_settings(resolved),
        llm=llm,
    )


def get_runtime(settings: Settings | None = None) -> WorkerRuntime:
    """The process-wide runtime, built on first use."""
    global _runtime
    if _runtime is None:
        with _lock:
            if _runtime is None:
                _runtime = build_runtime(settings)
    return _runtime


def set_runtime(runtime: WorkerRuntime) -> WorkerRuntime:
    """Install a runtime a host process built. The `dev-worker` seam."""
    global _runtime
    with _lock:
        _runtime = runtime
    return runtime


def reset_runtime() -> None:
    """Drop the cached runtime. Tests, and the worker between tasks in tests."""
    global _runtime
    with _lock:
        _runtime = None


class UnavailableFXRateProvider:
    """A provider that quotes nothing.

    `None` from `get_rate` is the port's honest answer for a pair this process
    cannot quote, and the salary policy turns it into `SALARY_UNKNOWN`. A rate
    written here instead would be a hard-coded exchange rate, which spec §56
    forbids and no test could disprove.
    """

    name = "unavailable"

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return False

    async def get_rate(self, base: str, quote: str) -> None:  # noqa: ARG002
        return None

    async def supports(self, base: str, quote: str) -> bool:  # noqa: ARG002
        return False


class WorkerRequestShim:
    """The `Request` shape the API's composition helpers read.

    `interfaces/api/routers/applications._engine` reads `request.app.state` for
    three things and nothing else: `settings`, `llm` and `event_bus`. Supplying
    those three from the same builders is what lets the worker reuse that wiring
    verbatim rather than grow a second copy of it.
    """

    __slots__ = ("app", "state")

    def __init__(self, *, settings: Settings, llm: Any, events: EventBus) -> None:
        self.app = SimpleNamespace(
            state=SimpleNamespace(settings=settings, llm=llm, event_bus=events),
            dependency_overrides={},
        )
        self.state = SimpleNamespace()


async def request_shim(runtime: WorkerRuntime) -> WorkerRequestShim:
    """The shim, with an LLM gateway resolved the way the app factory resolves one."""
    if runtime.llm is not None:
        return WorkerRequestShim(settings=runtime.settings, llm=runtime.llm, events=runtime.events)
    try:
        from app.infrastructure.llm.gateway import build_llm_gateway

        llm: Any = build_llm_gateway(runtime.settings)
    except Exception as exc:
        raise PermanentError(
            "the worker cannot run an application without an LLM gateway",
            details={"error_type": type(exc).__name__},
        ) from exc
    return WorkerRequestShim(settings=runtime.settings, llm=llm, events=runtime.events)


@dataclass(frozen=True, slots=True)
class _Workspace:
    """One unit of work, with the execution engine bound to it."""

    record: Any
    job: Job
    resumes: tuple[Any, ...]
    answers: Mapping[str, str]
    engine: Any


def application_workspace(
    runtime: WorkerRuntime,
) -> Callable[[Any], AbstractAsyncContextManager[Any]]:
    """The workspace factory the application task executes inside.

    It calls the API's own `_engine` and `_resumes` builders rather than
    re-deriving them. That is the whole reason this module may import a router:
    the planner's knowledge base — which facts the plan is allowed to see — is
    assembled in `_planner`, and a second copy of that assembly would be a second
    answer to "what may the planner read".
    """

    @contextlib.asynccontextmanager
    async def _open(request: Any) -> AsyncIterator[Any]:
        from fastapi import Request

        from app.interfaces.api.routers import applications as api_applications

        shim = await request_shim(runtime)
        shim.state.capability_uow_factory = runtime.uow_factory
        async with runtime.uow_factory() as uow:
            repositories = _repositories(uow)
            record = await repositories.applications.get_by_id(request.application_id)
            if record is None or record.candidate_id != request.candidate_id:
                raise PermanentError(
                    "the application does not exist",
                    details={"application_id": str(request.application_id)},
                )
            stored_job = await repositories.jobs.get(
                record.job_id, candidate_id=request.candidate_id
            )
            if stored_job is None:
                raise PermanentError(
                    "the application's job does not exist",
                    details={"job_id": str(record.job_id)},
                )
            job = record_to_job(stored_job)
            engine = await api_applications._engine(  # shared composition, deliberately
                uow=uow,
                request=cast("Request", shim),
                job=job,
                candidate_id=request.candidate_id,
                target_host=urlparse(job.apply_url or "").hostname or "",
            )
            workspace = _Workspace(
                record=record,
                job=job,
                resumes=await api_applications._resumes(  # shared composition, deliberately
                    uow, request.candidate_id
                ),
                answers=dict(
                    await api_applications._user_answers(  # shared composition, deliberately
                        uow, request.candidate_id, request.application_id
                    )
                ),
                engine=engine,
            )
            yield workspace
            await uow.commit()

    return _open


def _repositories(uow: SqlAlchemyUnitOfWork) -> Any:
    """The active transaction's repositories, or a refusal naming the fault."""
    repositories = uow.repositories
    if repositories is None:
        raise PermanentError(
            "the UnitOfWork is not active",
            details={"uow_type": type(uow).__name__},
        )
    return repositories


__all__ = [
    "UnavailableFXRateProvider",
    "WorkerRequestShim",
    "WorkerRuntime",
    "application_workspace",
    "build_runtime",
    "get_runtime",
    "request_shim",
    "reset_runtime",
    "set_runtime",
]
