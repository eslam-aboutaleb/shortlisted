"""Trace id propagation and structlog binding.

Every log line carries the correlation fields named in the master plan §5.9:
`trace_id`, `candidate_id`, `job_id`, `application_id`, `workflow_id`. Without
them, a bug report from the user cannot be tied to a run.

The incoming `X-Trace-Id` is honoured so a request that started in the frontend
keeps one id across the API, the queue and the LLM call log.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable

import structlog
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

TRACE_HEADER = "X-Trace-Id"
REQUEST_ID_HEADER = "X-Request-Id"

#: Fields bound into the logging context for the duration of a request.
BOUND_FIELDS = (
    "trace_id",
    "candidate_id",
    "job_id",
    "application_id",
    "workflow_id",
    "method",
    "path",
    "status_code",
    "duration_ms",
)


class TraceIdMiddleware(BaseHTTPMiddleware):
    """Generate or propagate `trace_id`, bind it, and echo it back."""

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        incoming = request.headers.get(TRACE_HEADER) or request.headers.get(REQUEST_ID_HEADER)
        # Accept a caller-supplied id but bound its length and character set:
        # an unbounded header is echoed into every log line and every response.
        trace_id = _sanitize(incoming) or uuid.uuid4().hex
        request.state.trace_id = trace_id

        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(
            trace_id=trace_id,
            method=request.method,
            path=request.url.path,
        )
        try:
            response = await call_next(request)
        finally:
            structlog.contextvars.clear_contextvars()
        response.headers[TRACE_HEADER] = trace_id
        return response


def _sanitize(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = "".join(ch for ch in value if ch.isalnum() or ch in "-_")[:64]
    return cleaned or None


def bind_context(**fields: object) -> None:
    """Bind correlation fields for the current async context."""
    structlog.contextvars.bind_contextvars(**{k: v for k, v in fields.items() if v is not None})


def clear_context() -> None:
    structlog.contextvars.clear_contextvars()


def current_trace_id() -> str | None:
    return structlog.contextvars.get_contextvars().get("trace_id")


__all__ = [
    "BOUND_FIELDS",
    "REQUEST_ID_HEADER",
    "TRACE_HEADER",
    "TraceIdMiddleware",
    "bind_context",
    "clear_context",
    "current_trace_id",
]
