"""Error taxonomy to HTTP mapping, with RFC 7807-style bodies.

The rules that matter:

* An unclassified error is a 500 with a `trace_id` and **no stack trace**.
  A stack trace in an API response leaks file paths and library versions.
* A `BlockedError` carries its `rule` so the UI can explain the refusal
  instead of showing a generic failure.
* `NeedsUserActionError` is a 409, not a 400: the request was well-formed, the
  system is waiting on a human.
* `AuthenticationError` is a 401, not a 409: an anonymous request is not a
  paused one, and a 409 would tell the client to wait for a user who was never
  there.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.domain.common.errors import (
    AuthenticationError,
    BlockedError,
    DomainError,
    NeedsUserActionError,
    PermanentError,
    TransientError,
    UnknownError,
)

#: Starlette renamed this status constant; the numeric value is stable.
HTTP_422 = 422

logger = logging.getLogger(__name__)

PROBLEM_TYPE = "application/problem+json"

#: Taxonomy -> HTTP status. Every entry is a direct `DomainError` subclass, so
#: none shadows another; `_status_for` still matches by isinstance, so a class
#: that extends one of these has to be listed before it, not after.
STATUS_BY_ERROR: dict[type[DomainError], int] = {
    TransientError: status.HTTP_503_SERVICE_UNAVAILABLE,
    PermanentError: HTTP_422,
    AuthenticationError: status.HTTP_401_UNAUTHORIZED,
    NeedsUserActionError: status.HTTP_409_CONFLICT,
    BlockedError: status.HTTP_403_FORBIDDEN,
    UnknownError: status.HTTP_500_INTERNAL_SERVER_ERROR,
}

#: The reverse mapping, for log lines that record an inbound error code.
CODE_BY_STATUS = {code: name.__name__ for name, code in STATUS_BY_ERROR.items()}


def trace_id_of(request: Request) -> str | None:
    return getattr(request.state, "trace_id", None)


def problem(
    *,
    status_code: int,
    title: str,
    detail: str,
    code: str,
    trace_id: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a problem+json body."""
    body: dict[str, Any] = {
        "type": f"https://job-agent.local/problems/{code}",
        "title": title,
        "status": status_code,
        "code": code,
        "detail": detail,
    }
    if trace_id:
        # The user can quote this; it is the only correlation handle exposed.
        body["trace_id"] = trace_id
    if extra:
        body.update(extra)
    return body


def register_exception_handlers(app: FastAPI) -> None:
    """Attach the taxonomy handlers. Idempotent."""

    @app.exception_handler(DomainError)
    async def _domain_error(request: Request, exc: DomainError) -> JSONResponse:
        status_code = _status_for(exc)
        trace_id = trace_id_of(request)
        extra: dict[str, Any] = {}
        if isinstance(exc, BlockedError) and exc.rule:
            extra["rule"] = exc.rule
        if isinstance(exc, (NeedsUserActionError, AuthenticationError)) and exc.prompt:
            # The actionable sentence travels with the problem body, so the UI
            # never has to hardcode a second copy of it.
            extra["prompt"] = exc.prompt
        if status_code >= 500:
            # Log the traceback server-side; never send it to the client.
            logger.exception(
                "unhandled domain error",
                extra={"trace_id": trace_id, "code": exc.code, "path": request.url.path},
            )
        else:
            logger.info(
                "domain error",
                extra={
                    "trace_id": trace_id,
                    "code": exc.code,
                    "status": status_code,
                    "path": request.url.path,
                },
            )
        return JSONResponse(
            status_code=status_code,
            content=problem(
                status_code=status_code,
                title=_title_for(exc),
                detail=exc.message,
                code=exc.code,
                trace_id=trace_id,
                extra=extra,
            ),
            media_type=PROBLEM_TYPE,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=HTTP_422,
            content=problem(
                status_code=HTTP_422,
                title="Invalid request",
                detail="The request body or query did not validate.",
                code="request_invalid",
                trace_id=trace_id_of(request),
                # Field names are safe to return; submitted values are not, since
                # they may contain a CV or a credential.
                extra={"errors": _safe_validation_errors(exc)},
            ),
            media_type=PROBLEM_TYPE,
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=problem(
                status_code=exc.status_code,
                title="HTTP error",
                detail=str(exc.detail),
                code=f"http_{exc.status_code}",
                trace_id=trace_id_of(request),
            ),
            media_type=PROBLEM_TYPE,
        )

    @app.exception_handler(Exception)
    # `exc` is intentionally unused: its message can contain a connection
    # string or candidate data, so only the server-side log gets it.
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:  # noqa: ARG001
        trace_id = trace_id_of(request)
        # The message is deliberately generic: the real exception may contain a
        # connection string, a prompt, or candidate data.
        logger.exception(
            "unhandled exception",
            extra={"trace_id": trace_id, "path": request.url.path},
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=problem(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                title="Internal error",
                detail="An unexpected error occurred. Quote the trace_id when reporting it.",
                code="internal_error",
                trace_id=trace_id,
            ),
            media_type=PROBLEM_TYPE,
        )


def _status_for(exc: DomainError) -> int:
    for error_type, code in STATUS_BY_ERROR.items():
        if isinstance(exc, error_type):
            return code
    return status.HTTP_500_INTERNAL_SERVER_ERROR


def _title_for(exc: DomainError) -> str:  # noqa: PLR0911 - one title per problem type
    if isinstance(exc, TransientError):
        return "Temporarily unavailable"
    if isinstance(exc, PermanentError):
        return "Request cannot be processed"
    if isinstance(exc, AuthenticationError):
        return "Sign in required"
    if isinstance(exc, NeedsUserActionError):
        return "Waiting for you"
    if isinstance(exc, BlockedError):
        return "Blocked by policy"
    if isinstance(exc, UnknownError):
        return "Internal error"
    return "Error"


def _safe_validation_errors(exc: RequestValidationError) -> list[dict[str, Any]]:
    """Field and message only. Never the submitted value."""
    out: list[dict[str, Any]] = []
    for err in exc.errors():
        out.append(
            {
                "field": ".".join(str(p) for p in err.get("loc", ())),
                "message": err.get("msg", "invalid"),
                "type": err.get("type", "invalid"),
            }
        )
    return out


__all__ = [
    "CODE_BY_STATUS",
    "PROBLEM_TYPE",
    "STATUS_BY_ERROR",
    "problem",
    "register_exception_handlers",
    "trace_id_of",
]
