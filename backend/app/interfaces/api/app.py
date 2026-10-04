"""FastAPI application factory.

Composition happens here and nowhere else. The factory wires concrete adapters
to domain ports and stores them on `app.state`; nothing in `domain/` or
`application/` knows that FastAPI, SQLAlchemy or LiteLLM exist.

Override any dependency by passing it to `create_app`. That is how the tests get
a `FakeLLMProvider` and an in-memory event bus without patching module globals.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.application.application.runs import RunRegistry
from app.config.settings import Settings, get_settings
from app.domain.ports import AuthProvider, EventBus, LLMProvider
from app.infrastructure.auth.local_single_user import LocalSingleUserAuth
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.events.bus import InProcessEventBus
from app.infrastructure.observability.logging_setup import Redactor, configure_logging
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.middleware.idempotency import IdempotencyMiddleware
from app.interfaces.api.middleware.trace import TraceIdMiddleware
from app.interfaces.api.routers import (
    analytics,
    applications,
    dashboard,
    discovery,
    health,
    jobs,
    profile,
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
    lifespan: Callable[[FastAPI], Any] | None = None,
    enable_docs: bool | None = None,
) -> FastAPI:
    """Build the ASGI application."""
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
        yield
        registry = getattr(app.state, "run_registry", None)
        if registry is not None:
            # Open browser sessions do not outlive the process.
            # `close_all` reports its own failures and does not raise,
            # so a stuck session cannot abort the rest of the teardown.
            await registry.close_all()
        await app.state.shutdown()

    @contextlib.asynccontextmanager
    async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with _default_lifespan(app):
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

    app.state.settings = resolved
    app.state.redactor = redactor
    app.state.event_bus = event_bus or InProcessEventBus()
    app.state.run_registry = RunRegistry()
    app.state.auth = auth_provider or LocalSingleUserAuth(
        api_token=resolved.auth.api_token,
        require_token=resolved.auth.require_token,
    )
    app.state.shutdown = _make_shutdown(resolved)

    # --- middleware -------------------------------------------------------
    # Order matters: trace id first, so every later log line and error body has
    # it; CORS outermost, so a preflight failure is still traceable.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved.server.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=["X-Trace-Id"],
        max_age=600,
    )
    app.add_middleware(TraceIdMiddleware)
    # Added last so it runs innermost: it needs the trace id already assigned,
    # and a replayed response must still carry one.
    app.add_middleware(IdempotencyMiddleware, uow_factory=SqlAlchemyUnitOfWork)

    register_exception_handlers(app)

    # --- routes -----------------------------------------------------------
    app.include_router(health.router, prefix=API_PREFIX)
    app.include_router(profile.router, prefix=API_PREFIX)
    app.include_router(resumes.router, prefix=API_PREFIX)
    app.include_router(settings_router.router, prefix=API_PREFIX)
    app.include_router(applications.router, prefix=API_PREFIX)
    app.include_router(jobs.router, prefix=API_PREFIX)
    app.include_router(discovery.router, prefix=API_PREFIX)
    app.include_router(dashboard.router, prefix=API_PREFIX)
    app.include_router(analytics.router, prefix=API_PREFIX)
    app.include_router(sse.router, prefix=API_PREFIX)
    app.include_router(_build_scaffold_router(), prefix=API_PREFIX)

    _register_metrics(app, resolved)
    return app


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

    A path leaves this tuple when its phase replaces it with a real router.
    `/api/jobs`, `/api/discovery/*`, `/api/dashboard/summary` and
    `/api/analytics/funnel` left it in Plan 06, and `/api/applications` in
    Plan 09; each is served by the router its plan added, which is included
    above and therefore matched first.
    """
    router = APIRouter(tags=["scaffold"])
    specs: tuple[tuple[str, tuple[str, ...], str], ...] = (
        ("/profile", ("PUT",), "Candidate profile"),
        ("/profile/facts", ("POST",), "Career facts"),
        ("/profile/facts/{fact_id}", ("DELETE", "PATCH"), "A career fact"),
        ("/resumes", ("GET",), "Uploaded resumes"),
        ("/resumes/{resume_id}/versions", ("GET", "POST"), "Tailored resume versions"),
        ("/resumes/{resume_id}/pdf", ("POST",), "Render a tailored resume to PDF"),
        ("/answer-bank", ("GET", "POST"), "Reusable answers"),
        ("/answer-bank/{answer_id}", ("PATCH", "DELETE"), "One reusable answer"),
        ("/sources", ("GET", "POST"), "Job sources"),
        ("/sources/{source_name}/compliance", ("GET", "POST"), "Compliance decision and override"),
        ("/analytics/responses", ("GET",), "Response and interview rates"),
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


def _make_shutdown(settings: Settings) -> Callable[[], Awaitable[None]]:
    async def _shutdown() -> None:
        engine = getattr(settings, "_engine", None)
        if engine is not None:
            with contextlib.suppress(Exception):
                await engine.dispose()

    return _shutdown


def _wrap(lifespan: Callable[[FastAPI], Any], app: FastAPI) -> Any:
    return lifespan(app)


__all__ = ["API_PREFIX", "create_app", "get_principal"]
