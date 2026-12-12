"""Health and readiness.

`/api/health` is a liveness probe: cheap, no authentication, no dependency
required. `/api/health/ready` is the one a supervisor or the frontend uses to
decide whether to offer real work; it touches each dependency and reports each
independently so a partial outage is diagnosable.

Neither endpoint ever returns a secret, a DSN, or a stack trace.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel, Field

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    """Liveness. Deliberately shallow."""

    status: str = "ok"
    service: str
    version: str = "0.1.0"
    environment: str
    time: datetime = Field(default_factory=lambda: datetime.now(UTC))


class DependencyHealth(BaseModel):
    name: str
    healthy: bool
    latency_ms: float | None = None
    detail: str | None = None


class ReadinessResponse(BaseModel):
    status: str
    dependencies: list[DependencyHealth]
    checked_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


async def _timed(name: str, probe: Any) -> DependencyHealth:
    """Run one probe, converting any failure into an unhealthy report."""
    started = time.perf_counter()
    try:
        result = await probe()
        healthy = bool(result if not hasattr(result, "healthy") else result.healthy)
    except Exception as exc:
        return DependencyHealth(
            name=name,
            healthy=False,
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
            # Type name only: an exception message can contain a DSN.
            detail=type(exc).__name__,
        )
    return DependencyHealth(
        name=name,
        healthy=healthy,
        latency_ms=round((time.perf_counter() - started) * 1000, 2),
        detail=None if healthy else "unhealthy",
    )


def _settings_of(request: Request) -> Any:
    """The settings the app was built with.

    Read from `app.state` rather than the process singleton: a test injects a
    Settings object, and an endpoint that ignores it reports the wrong
    environment.
    """
    return request.app.state.settings


@router.get("/health", response_model=HealthResponse, summary="Liveness probe")
async def health(request: Request) -> HealthResponse:
    settings = _settings_of(request)
    return HealthResponse(
        service=settings.observability.service_name,
        environment=settings.environment,
    )


@router.get(
    "/health/ready",
    response_model=ReadinessResponse,
    summary="Readiness probe with per-dependency status",
    responses={503: {"description": "One or more dependencies are unavailable"}},
)
async def readiness(request: Request, response: Response) -> ReadinessResponse:
    from app.infrastructure.db.engine import check_database
    from app.infrastructure.llm.gateway import check_llm_gateway

    settings = _settings_of(request)
    job_search_ready = await _has_configured_job_source(request)
    fit_scoring_ready = getattr(request.app.state, "scorer", None) is not None
    dependencies = [
        await _timed("database", lambda: check_database(settings)),
        await _timed("redis", lambda: _redis_probe(settings)),
        # The LLM gateway is optional in `local`: a candidate may run the whole
        # UI before adding an API key, so its absence is reported, not fatal.
        DependencyHealth(
            name="llm_gateway",
            healthy=await check_llm_gateway(settings),
            detail=(
                "Codex host login"
                if settings.llm.gateway_mode == "codex"
                else None
                if settings.llm.api_key
                else "no API key configured (optional)"
            ),
        ),
        DependencyHealth(
            name="job_search",
            healthy=job_search_ready,
            detail=(
                None
                if job_search_ready
                else (
                    "No configured job source, so nothing will be searched. Enable an "
                    "approved provider in deployment settings; GET "
                    "/api/connections/search/catalog lists what each one needs."
                )
            ),
        ),
        DependencyHealth(
            name="fit_scoring",
            healthy=fit_scoring_ready,
            detail=(
                None
                if fit_scoring_ready
                else "Fit scoring needs an LLM API key and a working embeddings provider."
            ),
        ),
    ]
    # The database and Redis are hard requirements: without them nothing persists.
    ready = all(d.healthy for d in dependencies if d.name in {"database", "redis"})
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadinessResponse(status="ready" if ready else "degraded", dependencies=dependencies)


async def _has_configured_job_source(request: Request) -> bool:
    """Whether the configured source registry can search at least one source."""
    registry = getattr(request.app.state, "sources", None)
    if registry is None:
        return False
    try:
        sources = tuple(registry.job_sources())
        for source in sources:
            if await source.is_configured():
                return True
    except Exception:
        # Readiness names the capability, never an adapter exception that may
        # contain a provider URL or other configuration detail.
        return False
    return False


async def _redis_probe(settings: Any) -> bool:
    try:
        import redis.asyncio as aioredis
    except ImportError:  # pragma: no cover - redis is a hard dependency
        return False
    client = aioredis.from_url(settings.redis.url, socket_connect_timeout=2)
    try:
        await client.ping()
        return True
    finally:
        await client.aclose()


__all__ = ["router"]
