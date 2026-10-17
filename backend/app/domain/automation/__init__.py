"""Automation domain models for autonomous discovery and batch application."""

from __future__ import annotations

from app.domain.automation.batch import (
    BatchItemStatus,
    BatchRun,
    BatchRunId,
    BatchRunItem,
    BatchRunItemRecord,
    BatchRunRecord,
    BatchRunStatus,
)
from app.domain.automation.policy import (
    AutoApplyMode,
    AutomationPolicy,
    PolicyRecord,
    SalaryUnknownPolicy,
)

__all__ = [
    "AutoApplyMode",
    "AutomationPolicy",
    "BatchItemStatus",
    "BatchRun",
    "BatchRunId",
    "BatchRunItem",
    "BatchRunItemRecord",
    "BatchRunRecord",
    "BatchRunStatus",
    "PolicyRecord",
    "SalaryUnknownPolicy",
]
