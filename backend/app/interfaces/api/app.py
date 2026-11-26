"""FastAPI application factory.

Composition happens here and nowhere else. The factory wires concrete adapters
to domain ports and stores them on `app.state`; nothing in `domain/` or
`application/` knows that FastAPI, SQLAlchemy or LiteLLM exist.

Override any dependency by passing it to `create_app`. That is how the tests get
a `FakeLLMProvider` and an in-memory event bus without patching module globals.

**Providers are opt-in.** The default composition registers the Greenhouse boards the
deployment names and the SerpAPI Google Jobs source only when its explicit settings
are enabled. Fit scoring is built when an LLM key and embeddings provider are
available, unless `APP_SCORING__ENABLED` switches it off. Exchange-rate support is
injected when available; with `APP_FX__ENABLED` off, which is the default, nothing
fetches rates. Explicitly injected adapters take precedence. With no provider
configuration, the app reports which capabilities are unavailable instead of
claiming coverage it cannot provide.

The factories that build these providers live in
`infrastructure/composition.py`, one per capability
(`build_source_registry`, `build_job_scorer`, `build_fx_provider`,
`build_ats_registry`).
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from typing import Any

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.application.application.runs import RunRegistry
from app.config.settings import Settings, get_settings
from app.domain.common.clock import SystemClock
from app.domain.common.ids import DEFAULT_CANDIDATE_ID
from app.domain.job.events import JobScorer
from app.domain.ports import AuthProvider, EventBus, FXRateProvider, LLMProvider
from app.infrastructure.auth import build_auth_provider
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.events.bus import InProcessEventBus
from app.infrastructure.observability.logging_setup import Redactor, configure_logging
from app.infrastructure.observability.otel import (
    OTLP_TRACE_HEADER,
    configure_telemetry,
    trace_propagation,
)
from app.infrastructure.sources.registry import SourceRegistry
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.middleware.idempotency import IdempotencyMiddleware
from app.interfaces.api.middleware.trace import TraceIdMiddleware
from app.interfaces.api.routers import (
    agentic,
    analytics,
    answer_bank,
    applications,
    assistant,
    auth,
    automation,
    browser_lease,
    campaigns,
    connections,
    dashboard,
    discovery,
    health,
    history,
    jobs,
    mcp_facade,
    mcp_grants,
    profile,
    resume_coach,
    resumes,
)
from app.interfaces.api.routers import settings as settings_router
from app.interfaces.api.routers.deps import get_principal
from app.interfaces.api.sse import stream as sse

logger = logging.getLogger(__name__)

API_PREFIX = "/api"
DESCRIPTION = """
Local-first job search and application agent.

Everything is scoped to one local candidate. The API binds to loopback, and
submission is always gated on an explicit human action.
""".strip()


def create_app(
    settings: Settings | None = None,
    *,
    llm_provider: LLMProvider | None = None,
    event_bus: EventBus | None = None,
    auth_provider: AuthProvider | None = None,
    sources: SourceRegistry | None = None,
    scorer: JobScorer | None = None,
    fx_provider: FXRateProvider | None = None,
    lifespan: Callable[[FastAPI], Any] | None = None,
    enable_docs: bool | None = None,
) -> FastAPI:
    """Build the ASGI application.

    `sources`, `scorer` and `fx_provider` are what the discovery pipeline reads
    off `app.state`. Callers may inject them; otherwise configured providers
    are built at composition time. An absent source discovers nothing, an
    absent scorer emits no `job.scored`, and an absent FX provider leaves
    cross-currency salary comparisons unknown. Readiness reports missing
    capabilities, and the app builds and runs in each state.
    """
    resolved = settings or get_settings()
    configure_logging(level=resolved.log_level, fmt=resolved.log_format)
    redactor = Redactor(resolved.security.redaction_patterns)

    @contextlib.asynccontextmanager
    async def _default_lifespan(app: FastAPI) -> AsyncIterator[None]:
        # A failed startup must not take the process down for a dependency the
        # user may not need yet: the LLM key is optional in `local`.
        try:
            from app.infrastructure.llm.gateway import LiteLLMGateway

            app.state.llm = llm_provider or LiteLLMGateway(resolved, redactor=redactor)
        except Exception:
            logger.warning("llm gateway unavailable; the app will start degraded", exc_info=True)
            app.state.llm = llm_provider
        if app.state.scorer is None and resolved.llm.api_key.strip():
            from app.infrastructure.composition import build_embeddings, build_job_scorer

            app.state.scorer = build_job_scorer(
                resolved,
                llm=app.state.llm,
                embeddings=build_embeddings(resolved),
                uow_factory=SqlAlchemyUnitOfWork,
                candidate_id=DEFAULT_CANDIDATE_ID,
                clock=SystemClock(),
            )
        yield
        # An adapter configured without a shared client opens its own httpx
        # transport, and nothing else in the process closes it. Best-effort:
        # one stuck transport must not abort the rest of the teardown, and
        # `close` is already idempotent about its own failures.
        try:
            from app.infrastructure.composition import close_sources

            await close_sources(getattr(app.state, "sources", None))
        except Exception:
            logger.warning("job sources did not close cleanly at shutdown", exc_info=True)
        registry = getattr(app.state, "run_registry", None)
        if registry is not None:
            # Open browser sessions do not outlive the process.
            # `close_all` reports its own failures and does not raise,
            # so a stuck session cannot abort the rest of the teardown.
            await registry.close_all()
        await app.state.shutdown()

    @contextlib.asynccontextmanager
    async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
        from app.interfaces.mcp.http import hosted_lifespan

        async with _default_lifespan(app), hosted_lifespan(app):
            if lifespan is not None:
                async with _wrap(lifespan, app):
                    yield
            else:
                yield

    docs_enabled = resolved.environment != "production" if enable_docs is None else enable_docs

    app = FastAPI(
        title="Job Application Agent",
        description=DESCRIPTION,
        version="0.1.0",
        lifespan=_lifespan,
        # Docs expose the full surface, so they are off in production.
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        openapi_url="/openapi.json" if docs_enabled else None,
    )

    app.state.model_provider_injected = llm_provider is not None
    app.state.settings = resolved
    app.state.redactor = redactor
    app.state.event_bus = event_bus or InProcessEventBus()
    app.state.run_registry = RunRegistry()
    app.state.auth = auth_provider or build_auth_provider(
        resolved,
        uow_factory=SqlAlchemyUnitOfWork,
    )
    _publish_providers(
        app,
        resolved,
        sources=sources,
        scorer=scorer,
        fx_provider=fx_provider,
    )

    # --- middleware -------------------------------------------------------
    # Order matters: trace id first, so every later log line and error body has
    # it; CORS outermost, so a preflight failure is still traceable.
    _register_cors(app, resolved)
    app.add_middleware(TraceIdMiddleware)
    # Added last so it runs innermost: it needs the trace id already assigned,
    # and a replayed response must still carry one.
    app.add_middleware(IdempotencyMiddleware, uow_factory=SqlAlchemyUnitOfWork)

    _register_telemetry(app, resolved)
    # Bound after telemetry so the same hook flushes the span processor.
    app.state.shutdown = _make_shutdown(resolved, app)

    register_exception_handlers(app)

    # --- routes -----------------------------------------------------------
    _include_routers(app)

    _register_metrics(app, resolved)
    return app


def _publish_providers(
    app: FastAPI,
    settings: Settings,
    *,
    sources: SourceRegistry | None,
    scorer: JobScorer | None,
    fx_provider: FXRateProvider | None,
) -> None:
    """Put the discovery pipeline's three providers on `app.state`.

    Assigned even when `None`, so what this process is capable of is one
    attribute read rather than "is the attribute there". `None` is a real answer
    for all three: the discovery router treats an absent registry as no sources,
    an absent scorer as no scoring and an absent provider as no rate.

    The providers themselves are built by `infrastructure/composition.py`; this
    only publishes what the caller was given.

    A caller that supplies no registry still gets the sources this deployment
    configured - its Greenhouse boards, and the opt-in SerpAPI source when its
    own settings are enabled - through the same `build_configured_sources` the
    worker runtime calls, so both composition roots register the same boards.
    With no boards configured and SerpAPI off, there is nothing to register and
    the slot stays `None`, exactly as it did before the boards were wired.
    """
    if sources is None:
        from app.infrastructure.composition import build_configured_sources, build_source_registry

        job_sources = build_configured_sources(settings)
        sources = build_source_registry(settings, job_sources=job_sources) if job_sources else None
    app.state.sources = sources
    app.state.scorer = scorer
    app.state.fx_provider = fx_provider


def _include_routers(app: FastAPI) -> None:
    """Every router, in the order that decides which path answers first.

    The lifecycle router for `/applications` is included before the read-only
    interview-intelligence one, which shares the prefix; the paths do not
    collide, so the order only has to stay stable. The scaffold router goes
    last: a path it still declares is outranked by the real router above, which
    is why a replaced path is *removed* from it rather than left to be shadowed.
    """
    app.include_router(health.router, prefix=API_PREFIX)
    from app.interfaces.api.routers import ats_capabilities, budgets, work_items

    app.include_router(ats_capabilities.router, prefix=API_PREFIX)
    app.include_router(budgets.router, prefix=API_PREFIX)
    app.include_router(work_items.router, prefix=API_PREFIX)
    app.include_router(auth.router, prefix=API_PREFIX)
    app.include_router(profile.router, prefix=API_PREFIX)
    app.include_router(resumes.router, prefix=API_PREFIX)
    app.include_router(resume_coach.router, prefix=API_PREFIX)
    app.include_router(answer_bank.router, prefix=API_PREFIX)
    app.include_router(settings_router.router, prefix=API_PREFIX)
    app.include_router(applications.router, prefix=API_PREFIX)
    app.include_router(jobs.router, prefix=API_PREFIX)
    app.include_router(mcp_facade.router, prefix=API_PREFIX)
    app.include_router(mcp_grants.router, prefix=API_PREFIX)
    from app.interfaces.mcp.http import install_hosted_mcp

    app.state.mcp_transport = install_hosted_mcp(app)
    app.include_router(discovery.router, prefix=API_PREFIX)
    app.include_router(dashboard.router, prefix=API_PREFIX)
    app.include_router(analytics.router, prefix=API_PREFIX)
    app.include_router(automation.router, prefix=API_PREFIX)
    app.include_router(agentic.router, prefix=API_PREFIX)
    app.include_router(assistant.router, prefix=API_PREFIX)
    app.include_router(campaigns.router, prefix=API_PREFIX)
    app.include_router(connections.router, prefix=API_PREFIX)
    from app.interfaces.api.routers import linkedin_session

    app.include_router(linkedin_session.router, prefix=API_PREFIX)
    app.include_router(browser_lease.router, prefix=API_PREFIX)
    # Spec §35: the record of what was sent. Two routers because one path hangs
    # off `/applications/{id}` and the other is its own search surface.
    app.include_router(history.snapshot_router, prefix=API_PREFIX)
    app.include_router(history.search_router, prefix=API_PREFIX)
    app.include_router(sse.router, prefix=API_PREFIX)
    app.include_router(_build_scaffold_router(), prefix=API_PREFIX)


def _register_cors(
    app: FastAPI, settings: Settings, *, expose: Sequence[str] = ("X-Trace-Id",)
) -> None:
    """CORS, with the headers a browser is allowed to read named explicitly.

    Registered as one middleware and re-registered by `_register_telemetry` when
    tracing adds a header, because `add_middleware` *prepends*: the second call
    is the outer one, so the exposed-header set is the union of both rather than
    whichever was registered last.
    """
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.server.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=list(expose),
        max_age=600,
    )


def _register_telemetry(app: FastAPI, settings: Settings) -> None:
    """Spec §64: install tracing, or prove by doing nothing that it is off.

    "Off" has to cost *nothing*, not merely little: a deployment that never
    opted in must not acquire a tracer provider, an exporter thread, or a
    middleware that opens a span per request. So the handle is configured first
    and nothing else happens unless it reports itself enabled.

    The handle lands on `app.state` so the lifespan shutdown and the workers
    reach the same one rather than configuring a second.
    """
    handle = configure_telemetry(settings)
    app.state.telemetry = handle
    if not handle.enabled:
        return
    app.add_middleware(trace_propagation)
    # A browser has to be able to read the collector's id off the stream it
    # holds open, so the header joins the exposed set.
    _register_cors(app, settings, expose=("X-Trace-Id", OTLP_TRACE_HEADER))


def _register_metrics(app: FastAPI, settings: Settings) -> None:
    if not settings.observability.metrics_enabled:
        return

    @app.get(settings.observability.metrics_path, include_in_schema=False)
    async def metrics_endpoint() -> Any:
        """Prometheus scrape. Unauthenticated on loopback only."""
        from starlette.responses import Response

        from app.infrastructure.observability.metrics import render_metrics

        payload, content_type = render_metrics()
        return Response(content=payload, media_type=content_type)


def _build_scaffold_router() -> APIRouter:
    """Every spec §73 endpoint, returning 501 until its phase lands.

    Declared up front so the OpenAPI document is the real contract from day one
    and the frontend's generated client compiles against a stable surface.

    A path leaves this tuple when a real router replaces it. `/api/jobs`,
    `/api/discovery/*`, `/api/dashboard/summary` and
    `/api/analytics/funnel` left it with the dashboard and analytics phase, and
    `/api/applications` with the application phase; each is served by its real
    router, which is included above and therefore matches first.

    `/api/profile` `PUT`, and `/api/profile/facts/{fact_id}` `PATCH`/`DELETE`,
    left it when the profile router began serving them, and
    `/api/analytics/responses` when the analytics router began serving both
    analytics paths. `/api/answer-bank` and `/api/answer-bank/{answer_id}`
    left it with the answer bank and unanswered-question triage phase, whose
    router also serves the two `/api/answer-bank/triage` routes. A path is removed
    from this tuple rather than left to be shadowed: the OpenAPI document is the
    contract, and a scaffold that is merely outranked by a real route is still a
    501 in the spec a client generates from.
    """
    router = APIRouter(tags=["scaffold"])
    specs: tuple[tuple[str, tuple[str, ...], str], ...] = (
        ("/profile/facts", ("POST",), "Career facts"),
        ("/resumes", ("GET",), "Uploaded resumes"),
        ("/resumes/{resume_id}/versions", ("GET", "POST"), "Tailored resume versions"),
        ("/resumes/{resume_id}/pdf", ("POST",), "Render a tailored resume to PDF"),
        ("/sources", ("GET", "POST"), "Job sources"),
        ("/sources/{source_name}/compliance", ("GET", "POST"), "Compliance decision and override"),
    )

    def not_implemented(path: str, method: str) -> Callable[..., Any]:
        async def _handler() -> Any:
            from fastapi import status as http_status
            from fastapi.responses import JSONResponse

            from app.interfaces.api.middleware.errors import problem

            return JSONResponse(
                status_code=http_status.HTTP_501_NOT_IMPLEMENTED,
                content=problem(
                    status_code=http_status.HTTP_501_NOT_IMPLEMENTED,
                    title="Not implemented",
                    detail=f"{method} {path} is declared but not yet implemented.",
                    code="not_implemented",
                ),
                media_type="application/problem+json",
            )

        return _handler

    for path, methods, summary in specs:
        for method in methods:
            router.add_api_route(
                path,
                not_implemented(path, method),
                methods=[method],
                summary=summary,
                name=f"{method.lower()}_{path.replace('/', '_').strip('_')}",
            )
    return router


def _make_shutdown(settings: Settings, app: FastAPI | None = None) -> Callable[[], Awaitable[None]]:
    async def _shutdown() -> None:
        engine = getattr(settings, "_engine", None)
        if engine is not None:
            with contextlib.suppress(Exception):
                await engine.dispose()
        # Flush the span processor before the process goes away. A batch
        # processor holds spans in memory, and a clean exit that drops them is
        # a trace with a hole in the middle of it. `shutdown` is idempotent and
        # safe on a disabled handle, so this needs no branch.
        telemetry = getattr(getattr(app, "state", None), "telemetry", None)
        if telemetry is not None:
            telemetry.shutdown()

    return _shutdown


def _wrap(lifespan: Callable[[FastAPI], Any], app: FastAPI) -> Any:
    return lifespan(app)


__all__ = ["API_PREFIX", "create_app", "get_principal"]
