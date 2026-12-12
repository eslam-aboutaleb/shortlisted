"""Notify the host of authenticated dashboard actions without forwarding secrets."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from app.infrastructure.auth.local_single_user import normalize_headers
from app.infrastructure.host_bridge import enqueue, finalize

logger = logging.getLogger(__name__)
CONFIG_ROOTS = frozenset(
    {
        "settings",
        "standing-facts",
        "profile",
        "resumes",
        "automation",
        "campaigns",
        "connections",
        "options",
        "decisions",
        "answer-bank",
        "mcp-grants",
    }
)
SEARCH_PATHS = {"/api/search", "/api/discovery/run", "/api/fit-scans"}


def safe_values(value: Any, depth: int = 0) -> Any:
    """Bound configuration data; credentials never belong in model context."""
    if depth > 6:
        return "[nested data omitted]"
    if isinstance(value, dict):
        return {
            str(key)[:64]: (
                "[redacted]"
                if re.search(
                    r"secret|password|token|api.?key|credential|private.?key", str(key), re.I
                )
                else safe_values(item, depth + 1)
            )
            for key, item in list(value.items())[:50]
        }
    if isinstance(value, list):
        return [safe_values(item, depth + 1) for item in value[:50]]
    if isinstance(value, str):
        return value[:300]
    return value


def action_kind(method: str, path: str) -> str | None:
    connection_test = path.startswith("/api/connections/") and not path.endswith(
        ("/configure", "/disconnect")
    )
    if (
        method not in {"POST", "PUT", "PATCH", "DELETE"}
        or connection_test
        or path.endswith("/preview")
    ):
        return None
    if path in SEARCH_PATHS:
        return "search_requested" if path != "/api/fit-scans" else "fit_scan_requested"
    special = (
        path.startswith("/api/mcp/grants")
        or path == "/api/sources/linkedin/session"
        or (path.startswith("/api/jobs/") and path.endswith(("/shortlist", "/not-interested")))
    )
    parts = path.strip("/").split("/")
    config = len(parts) >= 2 and parts[0] == "api" and parts[1] in CONFIG_ROOTS
    return "configuration_changed" if special or config else None


async def request_payload(request: Request, kind: str | None) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    if kind and request.headers.get("content-type", "").startswith("application/json"):
        # Send bounded configuration values, omitting credential surfaces and upload bytes.
        body = await request.body()
        if len(body) <= 65536:
            try:
                data = json.loads(body)
                if isinstance(data, dict):
                    if not request.url.path.startswith(
                        (
                            "/api/connections",
                            "/api/settings/options",
                            "/api/sources",
                            "/api/mcp/grants",
                        )
                    ):
                        safe = safe_values(data)
                        if len(json.dumps(safe)) <= 8000:
                            payload["values"] = safe
                    payload["changed_fields"] = sorted(str(key)[:64] for key in data)[:50]
                    if kind == "search_requested" and isinstance(data.get("idempotency_key"), str):
                        payload["search_key"] = data["idempotency_key"][:255]
            except (ValueError, UnicodeError):
                pass
    return payload


class HostBridgeMiddleware(BaseHTTPMiddleware):
    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        enabled = request.app.state.settings.host_bridge.enabled
        kind = action_kind(request.method, request.url.path) if enabled else None
        payload = await request_payload(request, kind)
        event_id = None
        failed = False
        if kind:
            principal = await request.app.state.auth.authenticate(
                normalize_headers(request.headers)
            )
            if principal is not None:
                payload["method"] = request.method
                key = payload.get("search_key") or str(getattr(request.state, "trace_id", uuid4()))
                try:
                    event_id = await enqueue(
                        str(principal.candidate_id),
                        kind,
                        request.url.path,
                        payload,
                        f"{kind}:{request.url.path}:{key}",
                        state="awaiting_result",
                    )
                except Exception:
                    failed = True
                    logger.exception("host intent could not be recorded")
        response = await call_next(request)
        if event_id:
            try:
                await finalize(event_id, response.status_code)
                response.headers["X-Shortlisted-Host-Event"] = event_id
            except Exception:
                failed = True
                logger.exception("saved dashboard action needs host reconciliation")
        if failed:
            response.headers["X-Shortlisted-Host-Delivery"] = "failed"
        return response
