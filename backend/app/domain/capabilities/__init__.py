"""Unified capability registry and execution interfaces (Issue #4)."""

from app.domain.capabilities.models import (
    CapabilityDefinition,
    CapabilityScope,
    ExecutionContext,
    ExecutionReceipt,
    ToolOrigin,
)
from app.domain.capabilities.registry import CapabilityRegistry

__all__ = [
    "CapabilityDefinition",
    "CapabilityRegistry",
    "CapabilityScope",
    "ExecutionContext",
    "ExecutionReceipt",
    "ToolOrigin",
]
