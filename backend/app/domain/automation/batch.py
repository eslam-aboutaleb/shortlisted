"""Batch run value objects and models for durable multi-job execution.

Spec Plan 42: A batch run represents a candidate-approved set of jobs executed
with isolated per-job state, bounded concurrency, and idempotent execution.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from app.domain.automation.policy import AutoApplyMode
from app.domain.common.errors import PermanentError
from app.domain.common.ids import ApplicationId, BatchRunId, CandidateId, JobId


class BatchRunStatus(StrEnum):
    """Lifecycle status of an entire multi-job batch."""

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    COMPLETED = "COMPLETED"
    PARTIALLY_COMPLETED = "PARTIALLY_COMPLETED"
    CANCELLED = "CANCELLED"
    NEEDS_ATTENTION = "NEEDS_ATTENTION"
    FAILED = "FAILED"


class BatchItemStatus(StrEnum):
    """Lifecycle status of one job within a batch."""

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    CANCELLED = "CANCELLED"
    NEEDS_CANDIDATE_ACTION = "NEEDS_CANDIDATE_ACTION"


@dataclass(frozen=True, slots=True)
class BatchRun:
    """A multi-job batch execution request with immutable membership."""

    id: BatchRunId
    candidate_id: CandidateId
    mode: AutoApplyMode
    job_ids: tuple[JobId, ...]
    idempotency_key: str
    status: BatchRunStatus = BatchRunStatus.QUEUED
    policy_id: str | None = None
    total: int = 0
    succeeded: int = 0
    failed: int = 0
    skipped: int = 0
    uncertain: int = 0
    created_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None

    def __post_init__(self) -> None:
        if not self.job_ids:
            raise PermanentError(
                "job_ids must contain at least one job",
                details={"batch_id": str(self.id)},
            )
        if not self.idempotency_key:
            raise PermanentError(
                "idempotency_key is required for batch runs",
                details={"batch_id": str(self.id)},
            )


@dataclass(frozen=True, slots=True)
class BatchRunRecord:
    """Stored record of a batch run."""

    id: BatchRunId
    candidate_id: CandidateId
    mode: AutoApplyMode
    job_ids: tuple[JobId, ...]
    idempotency_key: str
    status: BatchRunStatus
    policy_id: str | None
    total: int
    succeeded: int
    failed: int
    skipped: int
    uncertain: int
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


@dataclass(frozen=True, slots=True)
class BatchRunItem:
    """Child application progress record within a batch."""

    id: str
    batch_run_id: BatchRunId
    candidate_id: CandidateId
    job_id: JobId
    status: BatchItemStatus = BatchItemStatus.QUEUED
    application_id: ApplicationId | None = None
    attempt: int = 0
    policy_version: int = 1
    error_detail: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class BatchRunItemRecord:
    """Stored record of a batch item."""

    id: str
    batch_run_id: BatchRunId
    candidate_id: CandidateId
    job_id: JobId
    status: BatchItemStatus
    application_id: ApplicationId | None
    attempt: int
    policy_version: int
    error_detail: str | None
    created_at: datetime
    updated_at: datetime


__all__ = [
    "BatchItemStatus",
    "BatchRun",
    "BatchRunId",
    "BatchRunItem",
    "BatchRunItemRecord",
    "BatchRunRecord",
    "BatchRunStatus",
]
