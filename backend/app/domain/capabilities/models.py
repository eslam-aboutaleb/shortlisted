"""Unified capability models and execution receipts for native, MCP, and WebMCP tools (Issue #4)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any


class CapabilityScope(StrEnum):
    """Execution authority and risk level of a capability."""

    READ = "read"
    MUTATION_SAFE = "mutation_safe"
    MUTATION_GATED = "mutation_gated"  # Requires explicit candidate authorization before execution
    ADMIN = "admin"


class ToolOrigin(StrEnum):
    """Where the capability originates from."""

    NATIVE = "native"
    MCP = "mcp"
    WEBMCP = "webmcp"


@dataclass(frozen=True, slots=True)
class CapabilityDefinition:
    """The authoritative definition of an available operation across runtime transports."""

    name: str
    origin: ToolOrigin
    scope: CapabilityScope
    description: str
    parameters_schema: dict[str, Any]
    provider: str
    version: str = "1.0.0"
    requires_browser: bool = False
    rate_limit_per_min: int | None = None
    cost_per_call_usd: float = 0.0

    def as_llm_schema(self) -> dict[str, Any]:
        """Convert into a provider-neutral OpenAI/Anthropic/Gemini function declaration schema."""
        return {
            "name": self.name,
            "description": f"[{self.origin.upper()}:{self.provider}] {self.description}",
            "parameters": self.parameters_schema,
        }


@dataclass(frozen=True, slots=True)
class ExecutionContext:
    """Runtime context and constraints enforced before invoking any tool."""

    candidate_id: str
    campaign_id: str | None = None
    application_id: str | None = None
    grant_id: str | None = None
    policy_version: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ExecutionReceipt:
    """Immutable proof of tool invocation outcome and provenance."""

    call_id: str
    tool_name: str
    origin: ToolOrigin
    provider: str
    success: bool
    result: Any = None
    error: str | None = None
    duration_ms: float = 0.0
    audit_ref: str = ""
    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def as_dict(self) -> dict[str, Any]:
        return {
            "call_id": self.call_id,
            "tool_name": self.tool_name,
            "origin": self.origin.value,
            "provider": self.provider,
            "success": self.success,
            "result": self.result,
            "error": self.error,
            "duration_ms": self.duration_ms,
            "audit_ref": self.audit_ref,
            "timestamp": self.timestamp,
        }
