"""Bounded Streamable HTTP sessions using the pinned official MCP SDK.

Endpoints and read tool names come from operator configuration. Candidate input
cannot configure an endpoint or command. No stdio/subprocess transport is exposed.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx
from jsonschema import Draft202012Validator
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.domain.capabilities.registry import validate_tool_schema
from app.domain.common.errors import PermanentError, TransientError
from app.infrastructure.observability.logging_setup import Redactor


class CircuitBreakerOpenError(TransientError):
    """The endpoint is temporarily unavailable."""


class UncertainToolOutcomeError(TransientError):
    """A write may have reached its destination; reconcile before retrying."""


@dataclass
class CircuitBreaker:
    failure_threshold: int = 3
    recovery_timeout_seconds: float = 30
    failure_count: int = 0
    last_failure_time: float = 0

    def record_success(self) -> None:
        self.failure_count = 0
        self.last_failure_time = 0

    def record_failure(self) -> None:
        self.failure_count += 1
        self.last_failure_time = time.monotonic()

    def allow_request(self) -> bool:
        return (
            self.failure_count < self.failure_threshold
            or time.monotonic() - self.last_failure_time >= self.recovery_timeout_seconds
        )


@dataclass(frozen=True, slots=True)
class McpToolDescription:
    name: str
    description: str
    input_schema: dict[str, Any]


class McpClient:
    def __init__(
        self,
        endpoint: str,
        *,
        candidate_id: str,
        allowed_hosts: frozenset[str],
        api_key: str = "",
        timeout: float = 15,
        max_read_retries: int = 2,
        read_tools: frozenset[str] = frozenset(),
        circuit_breaker: CircuitBreaker | None = None,
    ) -> None:
        target = urlsplit(endpoint)
        if (
            target.scheme != "https"
            or not target.hostname
            or target.hostname not in allowed_hosts
            or target.username
            or target.password
            or target.query
            or target.fragment
            or not candidate_id
        ):
            raise PermanentError("MCP endpoint must be an operator-allowlisted HTTPS destination")
        self.endpoint = endpoint
        self.candidate_id = candidate_id
        self._api_key = api_key
        self.timeout = timeout
        self.max_read_retries = min(max(max_read_retries, 0), 3)
        self._read_tools = read_tools
        self._circuit_breaker = circuit_breaker or CircuitBreaker()
        self._disconnected = False

    async def disconnect(self) -> None:
        # An in-flight request finishes or reaches its deadline; it is never
        # rerouted. New calls are refused even after a previous probe succeeded.
        self._disconnected = True
        self._api_key = ""

    async def _validate_destination(self) -> None:
        host = urlsplit(self.endpoint).hostname
        assert host is not None
        addresses = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(row[4][0]).is_global for row in addresses):
            raise PermanentError("MCP destination resolved to an unsafe address")

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[ClientSession]:
        if self._disconnected:
            raise PermanentError("MCP connection is disconnected")
        if not self._circuit_breaker.allow_request():
            raise CircuitBreakerOpenError("MCP circuit breaker is open")
        await self._validate_destination()
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}

        async def reject_redirect(response: httpx.Response) -> None:
            # The SDK follows same-origin redirects regardless of follow_redirects.
            # Keep operator endpoint selection authoritative for reads and writes.
            if response.is_redirect:
                response.raise_for_status()

        async with (
            httpx.AsyncClient(
                headers=headers,
                timeout=self.timeout,
                follow_redirects=False,
                trust_env=False,
                event_hooks={"response": [reject_redirect]},
            ) as http,
            streamable_http_client(self.endpoint, http_client=http) as (read, write, _),
            ClientSession(
                read, write, read_timeout_seconds=timedelta(seconds=self.timeout)
            ) as session,
        ):
            await session.initialize()
            yield session

    async def initialize(self) -> dict[str, Any]:
        async with asyncio.timeout(self.timeout):
            async with self._session() as session:
                result = await session.send_ping()
                return {"reachable": result is not None}

    async def list_tools(self) -> list[McpToolDescription]:
        async with asyncio.timeout(self.timeout):
            async with self._session() as session:
                result = await session.list_tools()
                return [
                    McpToolDescription(tool.name, tool.description or "", tool.inputSchema)
                    for tool in result.tools
                ]

    async def call_tool(
        self, name: str, arguments: dict[str, Any], *, is_read: bool = False
    ) -> Any:
        if is_read and name not in self._read_tools:
            raise PermanentError("Read retries require an operator-allowlisted read operation")
        attempts = self.max_read_retries + 1 if is_read else 1
        for attempt in range(attempts):
            try:
                async with asyncio.timeout(self.timeout):
                    async with self._session() as session:
                        return await self._call_session(session, name, arguments)
            except PermanentError:
                raise
            except Exception as exc:
                # anyio task groups wrap errors raised inside an SDK session.
                # A schema/policy refusal is still permanent after that wrap.
                failures: list[BaseException] = [exc]
                while any(isinstance(error, BaseExceptionGroup) for error in failures):
                    failures = [
                        nested
                        for error in failures
                        for nested in (
                            error.exceptions if isinstance(error, BaseExceptionGroup) else [error]
                        )
                    ]
                if failures and all(isinstance(error, PermanentError) for error in failures):
                    raise PermanentError("MCP operation refused") from exc
                self._circuit_breaker.record_failure()
                if not is_read:
                    raise UncertainToolOutcomeError(
                        "MCP write outcome is uncertain; reconcile before retry"
                    ) from exc
                if attempt + 1 >= attempts:
                    raise TransientError("MCP read failed") from exc
                await asyncio.sleep(0.25 * (2**attempt))
        raise TransientError("MCP read failed")

    async def _call_session(
        self, session: ClientSession, name: str, arguments: dict[str, Any]
    ) -> Any:
        tools = (await session.list_tools()).tools
        tool = next((item for item in tools if item.name == name), None)
        if tool is None:
            raise PermanentError("Tool is unavailable or its schema changed")
        try:
            validate_tool_schema(tool.inputSchema)
            if tool.outputSchema is not None:
                validate_tool_schema(tool.outputSchema)
        except ValueError as exc:
            raise PermanentError("Unsupported MCP tool schema") from exc
        if not Draft202012Validator(tool.inputSchema).is_valid(arguments):
            raise PermanentError("Tool arguments do not match the current schema")
        result = await session.call_tool(name, arguments)
        if result.isError:
            raise PermanentError("MCP provider reported a tool failure")
        self._circuit_breaker.record_success()
        return Redactor().value("result", self._parse_tool_result(result.model_dump(by_alias=True)))

    @staticmethod
    def _parse_tool_result(result: dict[str, Any]) -> Any:
        if result.get("isError"):
            raise PermanentError("MCP provider reported a tool failure")
        if result.get("structuredContent") is not None:
            return result["structuredContent"]
        text = "\n".join(
            str(item.get("text", ""))
            for item in result.get("content", [])
            if item.get("type") == "text"
        )
        if not text:
            return result
        try:
            return json.loads(text)
        except ValueError:
            return text
