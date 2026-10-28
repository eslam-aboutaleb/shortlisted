"""HTTP client the stdio launcher uses to reach the authenticated facade.

Credentials come from the trusted launch environment, never from tool
arguments, results, or model context.
"""

from __future__ import annotations

import contextlib
import ipaddress
import json
import os
from typing import Any

import httpx

from app.application.capabilities.external import TOOLS_BY_NAME, ErrorCode, failure

URL_ENV = "JOB_AGENT_MCP_BACKEND_URL"
TOKEN_ENV = "JOB_AGENT_MCP_API_TOKEN"  # noqa: S105 - env var name, not a secret
DEFAULT_URL = "http://127.0.0.1:8000"
_TIMEOUT = httpx.Timeout(30.0, connect=5.0)
MAX_RESPONSE_BYTES = 1024 * 1024


def _backend_url(value: str) -> str:
    try:
        url = httpx.URL(value)
        loopback = url.host == "localhost"
        if not loopback:
            with contextlib.suppress(ValueError):
                loopback = ipaddress.ip_address(url.host).is_loopback
        if (
            not url.host
            or url.username
            or url.password
            or url.query
            or url.fragment
            or url.path not in ("", "/")
            or (url.scheme != "https" and not (url.scheme == "http" and loopback))
        ):
            raise ValueError("Invalid backend origin")
    except (httpx.InvalidURL, ValueError) as exc:
        raise ValueError("MCP backend requires an HTTPS or loopback HTTP origin.") from exc
    return str(url).rstrip("/")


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
            base_url=_backend_url(base_url or os.environ.get(URL_ENV) or DEFAULT_URL)
            + "/api/mcp/v1",
            headers=headers,
            timeout=_TIMEOUT,
            transport=transport,
            follow_redirects=False,
            trust_env=False,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> tuple[int, Any]:
        async with self._http.stream(method, path, json=payload) as response:
            if response.status_code != 200:
                return response.status_code, None
            chunks = bytearray()
            async for chunk in response.aiter_bytes():
                if len(chunks) + len(chunk) > MAX_RESPONSE_BYTES:
                    raise ValueError("Backend response exceeds the size limit")
                chunks.extend(chunk)
            return response.status_code, json.loads(chunks)

    async def list_tools(self) -> list[dict[str, Any]]:
        try:
            status, body = await self._request("GET", "/tools")
        except (httpx.HTTPError, ValueError):
            return []
        if status != 200 or not isinstance(body, dict) or not isinstance(body.get("tools"), list):
            return []
        # The backend determines grants; the installed catalog defines schemas and descriptions.
        names = {
            d.get("name")
            for d in body["tools"]
            if isinstance(d, dict) and isinstance(d.get("name"), str)
        }
        return [tool.descriptor() for name, tool in TOOLS_BY_NAME.items() if name in names]

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:  # noqa: PLR0911
        if name not in TOOLS_BY_NAME:
            return failure(ErrorCode.NOT_FOUND, "Unknown tool.")
        try:
            status, body = await self._request("POST", f"/tools/{name}", {"arguments": arguments})
        except httpx.HTTPError:
            return failure(ErrorCode.UNAVAILABLE, "The job assistant backend is not reachable.")
        except ValueError:
            return failure(
                ErrorCode.INTERNAL, "The backend returned an invalid or oversized response."
            )
        if status in (401, 403):
            return failure(ErrorCode.FORBIDDEN, "The backend rejected the configured credential.")
        if status == 404:
            return failure(ErrorCode.UNAVAILABLE, "MCP access is not enabled on the backend.")
        if status != 200:
            return failure(ErrorCode.UNAVAILABLE, "The backend could not complete the request.")
        return body if isinstance(body, dict) else failure(ErrorCode.INTERNAL, "Bad response.")
