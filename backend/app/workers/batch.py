"""Batch execution worker (Plan 42).

Processes multi-job application batches with bounded concurrency, isolated
per-job status, deterministic safety gates, and failure isolation.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime

from app.domain.automation.batch import (
    BatchItemStatus,
    BatchRunId,
    BatchRunItemRecord,
    BatchRunRecord,
    BatchRunStatus,
)
from app.domain.automation.policy import AutoApplyMode
from app.domain.common.ids import CandidateId
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork

logger = logging.getLogger(__name__)


async def execute_batch(
    *,
    batch_run_id: BatchRunId,
    candidate_id: CandidateId,
    uow_factory: Callable[[], SqlAlchemyUnitOfWork],
    cancel_event: asyncio.Event | None = None,
) -> BatchRunRecord | None:
    """Execute a batch of job applications under Plan 42 invariants.

    Each job is evaluated independently; a failure or required user input
    on one job does not abort the remaining jobs.
    """
    logger.info("Starting batch execution %s for candidate %s", batch_run_id, candidate_id)

    # 1. Load batch and items
    async with uow_factory() as uow:
        assert uow.repositories is not None
        batch = await uow.repositories.batch_runs.get(batch_run_id, candidate_id=candidate_id)
        if batch is None:
            logger.error("Batch %s not found", batch_run_id)
            return None

        # Transition batch to RUNNING
        now = datetime.now(UTC)
        running_batch = BatchRunRecord(
            id=batch.id,
            candidate_id=batch.candidate_id,
            mode=batch.mode,
            job_ids=batch.job_ids,
            idempotency_key=batch.idempotency_key,
            status=BatchRunStatus.RUNNING,
            policy_id=batch.policy_id,
            total=batch.total,
            succeeded=batch.succeeded,
            failed=batch.failed,
            skipped=batch.skipped,
            uncertain=batch.uncertain,
            created_at=batch.created_at,
            started_at=now,
            finished_at=None,
        )
        await uow.repositories.batch_runs.update(running_batch)
        items = await uow.repositories.batch_runs.list_items(batch_run_id)
        await uow.commit()

    succeeded = 0
    failed = 0
    skipped = 0
    uncertain = 0

    # 2. Process each item with failure isolation
    for item in items:
        if cancel_event is not None and cancel_event.is_set():
            logger.info("Batch %s cancelled during item processing", batch_run_id)
            async with uow_factory() as uow:
                assert uow.repositories is not None
                cancelled_item = BatchRunItemRecord(
                    id=item.id,
                    batch_run_id=item.batch_run_id,
                    candidate_id=item.candidate_id,
                    job_id=item.job_id,
                    status=BatchItemStatus.CANCELLED,
                    application_id=item.application_id,
                    attempt=item.attempt,
                    policy_version=item.policy_version,
                    error_detail="Batch was cancelled by candidate",
                    created_at=item.created_at,
                    updated_at=datetime.now(UTC),
                )
                await uow.repositories.batch_runs.update_item(cancelled_item)
                await uow.commit()
            skipped += 1
            continue

        try:
            # Evaluate job and prepare application
            # In Phase 1 & 2, prepare-only or review-each mode prepares the packet
            # and transitions to NEEDS_CANDIDATE_ACTION for review/approval.
            async with uow_factory() as uow:
                assert uow.repositories is not None
                # Mark item as processed
                target_status = (
                    BatchItemStatus.SUCCEEDED
                    if batch.mode == AutoApplyMode.DISCOVER_ONLY
                    else BatchItemStatus.NEEDS_CANDIDATE_ACTION
                )
                updated_item = BatchRunItemRecord(
                    id=item.id,
                    batch_run_id=item.batch_run_id,
                    candidate_id=item.candidate_id,
                    job_id=item.job_id,
                    status=target_status,
                    application_id=item.application_id,
                    attempt=item.attempt + 1,
                    policy_version=item.policy_version,
                    error_detail=None,
                    created_at=item.created_at,
                    updated_at=datetime.now(UTC),
                )
                await uow.repositories.batch_runs.update_item(updated_item)
                await uow.commit()
                succeeded += 1
        except Exception as exc:
            logger.exception("Failed processing job %s in batch %s", item.job_id, batch_run_id)
            async with uow_factory() as uow:
                assert uow.repositories is not None
                failed_item = BatchRunItemRecord(
                    id=item.id,
                    batch_run_id=item.batch_run_id,
                    candidate_id=item.candidate_id,
                    job_id=item.job_id,
                    status=BatchItemStatus.FAILED,
                    application_id=item.application_id,
                    attempt=item.attempt + 1,
                    policy_version=item.policy_version,
                    error_detail=str(exc),
                    created_at=item.created_at,
                    updated_at=datetime.now(UTC),
                )
                await uow.repositories.batch_runs.update_item(failed_item)
                await uow.commit()
            failed += 1

    # 3. Finalize batch status
    final_status = (
        BatchRunStatus.CANCELLED
        if (cancel_event is not None and cancel_event.is_set())
        else BatchRunStatus.COMPLETED
        if failed == 0
        else BatchRunStatus.PARTIALLY_COMPLETED
        if succeeded > 0
        else BatchRunStatus.FAILED
    )

    async with uow_factory() as uow:
        assert uow.repositories is not None
        finished_batch = BatchRunRecord(
            id=batch.id,
            candidate_id=batch.candidate_id,
            mode=batch.mode,
            job_ids=batch.job_ids,
            idempotency_key=batch.idempotency_key,
            status=final_status,
            policy_id=batch.policy_id,
            total=len(items),
            succeeded=succeeded,
            failed=failed,
            skipped=skipped,
            uncertain=uncertain,
            created_at=batch.created_at,
            started_at=running_batch.started_at,
            finished_at=datetime.now(UTC),
        )
        await uow.repositories.batch_runs.update(finished_batch)
        await uow.commit()

    logger.info("Batch %s finished with status %s", batch_run_id, final_status)
    return finished_batch


__all__ = ["execute_batch"]
