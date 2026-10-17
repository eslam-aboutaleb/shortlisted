"""Unit tests for the batch execution worker."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from tests.integration._persistent_uow import PersistentUnitOfWork

from app.domain.automation.batch import (
    BatchItemStatus,
    BatchRunId,
    BatchRunItemRecord,
    BatchRunRecord,
    BatchRunStatus,
)
from app.domain.automation.policy import AutoApplyMode
from app.domain.common.ids import CandidateId, JobId
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.workers.batch import execute_batch

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
async def test_batch_worker_executes_items_successfully() -> None:
    shared = MemorySession()

    def uow_factory() -> PersistentUnitOfWork:
        return PersistentUnitOfWork(shared)

    candidate_id = CandidateId("cand-batch-test")
    batch_id = BatchRunId("batch-worker-1")
    now = datetime.now(UTC)

    async with uow_factory() as uow:
        batch = BatchRunRecord(
            id=batch_id,
            candidate_id=candidate_id,
            mode=AutoApplyMode.REVIEW_EACH,
            job_ids=(JobId("j1"), JobId("j2")),
            idempotency_key="idemp-worker-1",
            status=BatchRunStatus.QUEUED,
            policy_id=None,
            total=2,
            succeeded=0,
            failed=0,
            skipped=0,
            uncertain=0,
            created_at=now,
            started_at=None,
            finished_at=None,
        )
        await uow.repositories.batch_runs.create(batch)
        for j in ("j1", "j2"):
            await uow.repositories.batch_runs.create_item(
                BatchRunItemRecord(
                    id=f"item-{j}",
                    batch_run_id=batch_id,
                    candidate_id=candidate_id,
                    job_id=JobId(j),
                    status=BatchItemStatus.QUEUED,
                    application_id=None,
                    attempt=0,
                    policy_version=1,
                    error_detail=None,
                    created_at=now,
                    updated_at=now,
                )
            )
        await uow.commit()

    # Execute batch
    result = await execute_batch(
        batch_run_id=batch_id,
        candidate_id=candidate_id,
        uow_factory=uow_factory,
    )

    assert result is not None
    assert result.status == BatchRunStatus.COMPLETED
    assert result.succeeded == 2
    assert result.failed == 0

    # Verify items were processed to NEEDS_CANDIDATE_ACTION (for review-each mode)
    async with uow_factory() as uow:
        items = await uow.repositories.batch_runs.list_items(batch_id)
        assert len(items) == 2
        for item in items:
            assert item.status == BatchItemStatus.NEEDS_CANDIDATE_ACTION
            assert item.attempt == 1


@pytest.mark.asyncio
async def test_batch_worker_respects_cancellation() -> None:
    shared = MemorySession()

    def uow_factory() -> PersistentUnitOfWork:
        return PersistentUnitOfWork(shared)

    candidate_id = CandidateId("cand-cancel-test")
    batch_id = BatchRunId("batch-worker-cancel")
    now = datetime.now(UTC)

    async with uow_factory() as uow:
        batch = BatchRunRecord(
            id=batch_id,
            candidate_id=candidate_id,
            mode=AutoApplyMode.REVIEW_EACH,
            job_ids=(JobId("j1"), JobId("j2")),
            idempotency_key="idemp-worker-cancel",
            status=BatchRunStatus.QUEUED,
            policy_id=None,
            total=2,
            succeeded=0,
            failed=0,
            skipped=0,
            uncertain=0,
            created_at=now,
            started_at=None,
            finished_at=None,
        )
        await uow.repositories.batch_runs.create(batch)
        for j in ("j1", "j2"):
            await uow.repositories.batch_runs.create_item(
                BatchRunItemRecord(
                    id=f"item-{j}",
                    batch_run_id=batch_id,
                    candidate_id=candidate_id,
                    job_id=JobId(j),
                    status=BatchItemStatus.QUEUED,
                    application_id=None,
                    attempt=0,
                    policy_version=1,
                    error_detail=None,
                    created_at=now,
                    updated_at=now,
                )
            )
        await uow.commit()

    cancel_event = asyncio.Event()
    cancel_event.set()  # Pre-cancelled

    result = await execute_batch(
        batch_run_id=batch_id,
        candidate_id=candidate_id,
        uow_factory=uow_factory,
        cancel_event=cancel_event,
    )

    assert result is not None
    assert result.status == BatchRunStatus.CANCELLED
    assert result.skipped == 2
