"""Typed dispatch shared by transports; domain services remain the policy authority."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from jsonschema import Draft202012Validator

from app.domain.capabilities.models import (
    CapabilityDefinition,
    CapabilityScope,
    ExecutionContext,
    ExecutionReceipt,
    ToolOrigin,
)

HandlerFunc = Callable[[dict[str, Any], ExecutionContext], Awaitable[Any]]
Authorize = Callable[[CapabilityDefinition, dict[str, Any], ExecutionContext], Awaitable[None]]


def validate_tool_schema(schema: dict[str, Any]) -> None:
    """Tool schemas cannot cause network/file access during argument validation."""
    pending: list[Any] = [schema]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            for key, value in item.items():
                if key in {"$ref", "$dynamicRef"} and (
                    not isinstance(value, str) or not value.startswith("#")
                ):
                    raise ValueError("Only local JSON Schema references are supported")
                pending.append(value)
        elif isinstance(item, list):
            pending.extend(item)
    Draft202012Validator.check_schema(schema)


class CapabilityRegistry:
    """Only registered operations run; grants and exclusions are checked in services.

    Transport annotations, model arguments and client approval booleans cannot
    authorize a mutation. Gated capabilities require an injected service check
    which re-reads persisted authority immediately before the handler.
    """

    def __init__(self, *, authorize: Authorize | None = None, deadline_seconds: float = 30) -> None:
        self._capabilities: dict[str, CapabilityDefinition] = {}
        self._handlers: dict[str, HandlerFunc] = {}
        self._authorize = authorize
        self._deadline_seconds = deadline_seconds

    def register(self, capability: CapabilityDefinition, handler: HandlerFunc) -> None:
        if capability.name in self._capabilities:
            raise ValueError("Capability already registered")
        validate_tool_schema(capability.parameters_schema)
        self._capabilities[capability.name] = capability
        self._handlers[capability.name] = handler

    def unregister(self, name: str) -> None:
        self._capabilities.pop(name, None)
        self._handlers.pop(name, None)

    def get(self, name: str) -> CapabilityDefinition | None:
        return self._capabilities.get(name)

    def list_capabilities(
        self,
        context: ExecutionContext | None = None,
        scope_filter: CapabilityScope | None = None,
    ) -> list[CapabilityDefinition]:
        del context
        return [
            cap
            for cap in self._capabilities.values()
            if scope_filter is None or cap.scope == scope_filter
        ]

    def as_llm_tools(self, context: ExecutionContext | None = None) -> list[dict[str, Any]]:
        return [
            cap.as_llm_schema()
            for cap in self.list_capabilities(context)
            if cap.scope not in {CapabilityScope.MUTATION_GATED, CapabilityScope.ADMIN}
            or self._authorize is not None
        ]

    async def dispatch(
        self,
        name: str,
        args: dict[str, Any],
        context: ExecutionContext,
        *,
        call_id: str | None = None,
    ) -> ExecutionReceipt:
        cap = self.get(name)
        receipt_id = call_id or str(uuid.uuid4())
        started = time.perf_counter()
        result: Any = None
        error: str | None = None
        try:
            if cap is None:
                raise LookupError("Unsupported capability")
            if not context.candidate_id:
                raise PermissionError("Candidate identity is required")
            errors = list(Draft202012Validator(cap.parameters_schema).iter_errors(args))
            if errors:
                raise ValueError("Invalid tool arguments")
            async with asyncio.timeout(self._deadline_seconds):
                if cap.scope in {CapabilityScope.MUTATION_GATED, CapabilityScope.ADMIN}:
                    if self._authorize is None:
                        raise PermissionError("Persisted authorization check is unavailable")
                    await self._authorize(cap, args, context)
                result = await self._handlers[name](args, context)
        except Exception as exc:
            # Provider errors can contain tokens, URLs with secrets, or CV text.
            error = type(exc).__name__
        return ExecutionReceipt(
            call_id=receipt_id,
            tool_name=name,
            origin=cap.origin if cap else ToolOrigin.NATIVE,
            provider=cap.provider if cap else "unavailable",
            success=error is None,
            result=result,
            error=error,
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
        )
