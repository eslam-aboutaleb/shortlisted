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

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from app.config.settings import Settings, get_settings
from app.domain.ports import AuthProvider, EventBus, LLMProvider
from app.infrastructure.auth.local_single_user import LocalSingleUserAuth
from app.infrastructure.events.bus import InProcessEventBus
from app.infrastructure.observability.logging_setup import Redactor, configure_logging
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.middleware.trace import TraceIdMiddleware
from app.interfaces.api.routers import health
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

    register_exception_handlers(app)

    # --- routes -----------------------------------------------------------
    app.include_router(health.router, prefix=API_PREFIX)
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
    """
    router = APIRouter(tags=["scaffold"])
    specs: tuple[tuple[str, tuple[str, ...], str], ...] = (
        ("/profile", ("GET", "PUT"), "Candidate profile"),
        ("/profile/facts", ("GET", "POST"), "Career facts"),
        ("/profile/facts/{fact_id}", ("DELETE", "PATCH"), "A career fact"),
        ("/resumes", ("GET", "POST"), "Uploaded resumes"),
        ("/resumes/{resume_id}/versions", ("GET", "POST"), "Tailored resume versions"),
        ("/resumes/{resume_id}/pdf", ("POST",), "Render a tailored resume to PDF"),
        ("/jobs", ("GET",), "Discovered and scored jobs"),
        ("/jobs/{job_id}", ("GET",), "One job with its match analysis"),
        ("/jobs/{job_id}/shortlist", ("POST", "DELETE"), "Shortlist a job"),
        ("/discovery/run", ("POST",), "Start a discovery run"),
        ("/discovery/runs", ("GET",), "Discovery run history"),
        ("/applications", ("GET", "POST"), "Applications"),
        ("/applications/{application_id}", ("GET", "PATCH"), "One application"),
        ("/applications/{application_id}/answers", ("GET", "PUT"), "Application answers"),
        ("/applications/{application_id}/submit", ("POST",), "Submit after review"),
        ("/applications/{application_id}/screenshot", ("GET",), "Latest screenshot"),
        ("/answer-bank", ("GET", "POST"), "Reusable answers"),
        ("/answer-bank/{answer_id}", ("PATCH", "DELETE"), "One reusable answer"),
        ("/settings", ("GET", "PUT"), "Search preferences and limits"),
        ("/dashboard/summary", ("GET",), "Funnel summary"),
        ("/sources", ("GET", "POST"), "Job sources"),
        ("/sources/{source_name}/compliance", ("GET", "POST"), "Compliance decision and override"),
        ("/analytics/funnel", ("GET",), "Funnel analytics"),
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


async def get_principal(request: Request) -> Any:
    """FastAPI dependency: the authenticated candidate."""
    auth: AuthProvider = request.app.state.auth
    from app.interfaces.api.middleware.errors import trace_id_of  # noqa: F401
    from app.interfaces.api.routers.deps import normalize_headers

    principal = await auth.authenticate(normalize_headers(request.headers))
    if principal is None:
        from app.domain.common.errors import NeedsUserActionError

        raise NeedsUserActionError("authentication required")
    request.state.candidate_id = principal.candidate_id
    return principal


Depends_principal = Depends(get_principal)

__all__ = ["API_PREFIX", "create_app", "get_principal"]
