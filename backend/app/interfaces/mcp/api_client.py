"""HTTP client the stdio launcher uses to reach the authenticated facade.

Credentials come from the trusted launch environment, never from tool
arguments, results, or model context.
"""

from __future__ import annotations

import os
from typing import Any

import httpx

from app.application.capabilities.external import TOOLS_BY_NAME, ErrorCode, failure

URL_ENV = "JOB_AGENT_MCP_BACKEND_URL"
TOKEN_ENV = "JOB_AGENT_MCP_API_TOKEN"  # noqa: S105 - env var name, not a secret
DEFAULT_URL = "http://127.0.0.1:8000"
_TIMEOUT = httpx.Timeout(30.0, connect=5.0)


class BackendClient:
    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        headers = {}
        token = token if token is not None else os.environ.get(TOKEN_ENV, "")
        if token:
            headers["x-api-token"] = token
        self._http = httpx.AsyncClient(
            base_url=(base_url or os.environ.get(URL_ENV) or DEFAULT_URL).rstrip("/")
            + "/api/mcp/v1",
            headers=headers,
            timeout=_TIMEOUT,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def list_tools(self) -> list[dict[str, Any]]:
        try:
            response = await self._http.get("/tools")
        except httpx.HTTPError:
            return []
        if response.status_code != 200:
            return []
        return list(response.json().get("tools", []))

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name not in TOOLS_BY_NAME:
            return failure(ErrorCode.NOT_FOUND, "Unknown tool.")
        try:
            response = await self._http.post(f"/tools/{name}", json={"arguments": arguments})
        except httpx.HTTPError:
            return failure(ErrorCode.UNAVAILABLE, "The job assistant backend is not reachable.")
        if response.status_code in (401, 403):
            return failure(ErrorCode.FORBIDDEN, "The backend rejected the configured credential.")
        if response.status_code == 404:
            return failure(ErrorCode.UNAVAILABLE, "MCP access is not enabled on the backend.")
        if response.status_code != 200:
            return failure(ErrorCode.UNAVAILABLE, "The backend could not complete the request.")
        body = response.json()
        return body if isinstance(body, dict) else failure(ErrorCode.INTERNAL, "Bad response.")
