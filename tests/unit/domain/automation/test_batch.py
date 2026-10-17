"""Unit tests for BatchRun and BatchRunItem value objects."""

from __future__ import annotations

import pytest

from app.domain.automation.batch import (
    BatchItemStatus,
    BatchRun,
    BatchRunId,
    BatchRunItem,
    BatchRunStatus,
)
from app.domain.automation.policy import AutoApplyMode
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, JobId


def test_batch_run_creation() -> None:
    batch = BatchRun(
        id=BatchRunId("batch-123"),
        candidate_id=CandidateId("test-candidate"),
        mode=AutoApplyMode.REVIEW_EACH,
        job_ids=(JobId("job-1"), JobId("job-2")),
        idempotency_key="idemp-key-1",
        total=2,
    )
    assert batch.status == BatchRunStatus.QUEUED
    assert len(batch.job_ids) == 2
    assert batch.idempotency_key == "idemp-key-1"


def test_batch_run_requires_jobs() -> None:
    with pytest.raises(PermanentError, match="job_ids must contain at least one job"):
        BatchRun(
            id=BatchRunId("batch-123"),
            candidate_id=CandidateId("test-candidate"),
            mode=AutoApplyMode.REVIEW_EACH,
            job_ids=(),
            idempotency_key="idemp-key-1",
        )


def test_batch_run_requires_idempotency_key() -> None:
    with pytest.raises(PermanentError, match="idempotency_key is required"):
        BatchRun(
            id=BatchRunId("batch-123"),
            candidate_id=CandidateId("test-candidate"),
            mode=AutoApplyMode.REVIEW_EACH,
            job_ids=(JobId("job-1"),),
            idempotency_key="",
        )


def test_batch_run_item_creation() -> None:
    item = BatchRunItem(
        id="item-1",
        batch_run_id=BatchRunId("batch-123"),
        candidate_id=CandidateId("test-candidate"),
        job_id=JobId("job-1"),
    )
    assert item.status == BatchItemStatus.QUEUED
    assert item.attempt == 0
