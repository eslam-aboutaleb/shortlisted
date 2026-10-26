"""Durable, review-only batches using the existing application planner.

A prepared packet is never counted as a submitted application. Unsupported
unattended submission modes are rejected by the API and worker alike.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.llm_scope import budgeted_worker
from app.domain.automation.batch import (
    BatchItemStatus,
    BatchRunId,
    BatchRunItemRecord,
    BatchRunRecord,
    BatchRunStatus,
)
from app.domain.automation.policy import AutoApplyMode
from app.domain.common.ids import ApplicationId, CandidateId
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.queue.celery_app import celery_app

TASK_NAME = "app.workers.batch.prepare"
SUPPORTED_MODES = frozenset({AutoApplyMode.PREPARE_ONLY, AutoApplyMode.REVIEW_EACH})
_TERMINAL = frozenset(
    {
        BatchRunStatus.CANCELLED,
        BatchRunStatus.COMPLETED,
        BatchRunStatus.PARTIALLY_COMPLETED,
        BatchRunStatus.FAILED,
        BatchRunStatus.NEEDS_ATTENTION,
    }
)
Processor = Callable[[BatchRunItemRecord], Awaitable[str]]


@asynccontextmanager
async def _claim(
    uow_factory: Callable[[], SqlAlchemyUnitOfWork], batch_id: BatchRunId
) -> AsyncIterator[bool]:
    # Transaction advisory lock is independent of the short row transactions:
    # pause/cancel can commit while planning, and a lost worker releases its lock.
    async with uow_factory() as uow:
        session = getattr(uow, "session", None)
        if isinstance(session, AsyncSession):
            acquired = await session.scalar(
                text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"batch:{batch_id}"},
            )
            if not acquired:
                yield False
                return
        yield True


@budgeted_worker
async def execute_batch(  # noqa: PLR0911, PLR0912, PLR0915
    *,
    batch_run_id: BatchRunId,
    candidate_id: CandidateId,
    uow_factory: Callable[[], SqlAlchemyUnitOfWork],
    processor: Processor | None = None,
    cancel_event: asyncio.Event | None = None,
) -> BatchRunRecord | None:
    async with _claim(uow_factory, batch_run_id) as acquired:
        if not acquired:
            return None
        async with uow_factory() as uow:
            assert uow.repositories is not None
            batch = await uow.repositories.batch_runs.get(batch_run_id, candidate_id=candidate_id)
            if batch is None or batch.status in _TERMINAL or batch.status == BatchRunStatus.PAUSED:
                return batch
            if batch.mode not in SUPPORTED_MODES:
                raise ValueError("This batch mode is not implemented; review each application")
            if processor is None:
                raise ValueError("A real application processor is required")
            batch = replace(
                batch,
                status=BatchRunStatus.RUNNING,
                started_at=batch.started_at or datetime.now(UTC),
            )
            await uow.repositories.batch_runs.update(batch)
            items = await uow.repositories.batch_runs.list_items(batch_run_id)
            await uow.commit()

        for original in items:
            # Re-read control state and item checkpoints, never replay terminal items.
            async with uow_factory() as uow:
                assert uow.repositories is not None
                current = await uow.repositories.batch_runs.get(
                    batch_run_id, candidate_id=candidate_id
                )
                assert current is not None
                if current.status != BatchRunStatus.RUNNING:
                    return current
                if current.policy_id:
                    policy = await uow.repositories.automation_policies.get_active(candidate_id)
                    if policy is None or policy.id != current.policy_id:
                        current = replace(
                            current, status=BatchRunStatus.CANCELLED, finished_at=datetime.now(UTC)
                        )
                        await uow.repositories.batch_runs.update(current)
                        await uow.commit()
                        return current
                if cancel_event is not None and cancel_event.is_set():
                    current = replace(
                        current, status=BatchRunStatus.CANCELLED, finished_at=datetime.now(UTC)
                    )
                    await uow.repositories.batch_runs.update(current)
                    await uow.commit()
                    return current
                fresh = await uow.repositories.batch_runs.list_items(batch_run_id)
                item = next(i for i in fresh if i.id == original.id)
                if item.status not in {BatchItemStatus.QUEUED, BatchItemStatus.RUNNING}:
                    continue
                item = replace(item, status=BatchItemStatus.RUNNING, attempt=item.attempt + 1)
                await uow.repositories.batch_runs.update_item(item)
                await uow.commit()
            try:
                application_id = await processor(item)
                if not application_id:
                    raise ValueError("Planner returned no application ID")
                result = replace(
                    item,
                    status=BatchItemStatus.NEEDS_CANDIDATE_ACTION,
                    application_id=ApplicationId(application_id),
                    error_detail=None,
                    updated_at=datetime.now(UTC),
                )
            except Exception as exc:
                result = replace(
                    item,
                    status=BatchItemStatus.FAILED,
                    error_detail=type(exc).__name__,
                    updated_at=datetime.now(UTC),
                )
            async with uow_factory() as uow:
                assert uow.repositories is not None
                current = await uow.repositories.batch_runs.get(
                    batch_run_id, candidate_id=candidate_id
                )
                assert current is not None
                # Keep a real planner receipt even when cancellation arrived during
                # planning, but never let worker finalization erase pause/cancel.
                await uow.repositories.batch_runs.update_item(result)
                await uow.commit()
                if current.status != BatchRunStatus.RUNNING:
                    return current

        async with uow_factory() as uow:
            assert uow.repositories is not None
            current = await uow.repositories.batch_runs.get(batch_run_id, candidate_id=candidate_id)
            assert current is not None
            if current.status != BatchRunStatus.RUNNING:
                return current
            items = await uow.repositories.batch_runs.list_items(batch_run_id)
            needs_review = any(i.status == BatchItemStatus.NEEDS_CANDIDATE_ACTION for i in items)
            failed = sum(i.status == BatchItemStatus.FAILED for i in items)
            final = replace(
                current,
                status=BatchRunStatus.NEEDS_ATTENTION
                if needs_review
                else BatchRunStatus.FAILED
                if failed
                else BatchRunStatus.COMPLETED,
                succeeded=0,
                failed=failed,
                skipped=sum(
                    i.status in {BatchItemStatus.SKIPPED, BatchItemStatus.CANCELLED} for i in items
                ),
                finished_at=datetime.now(UTC),
            )
            await uow.repositories.batch_runs.update(final)
            await uow.commit()
            return final


async def _run(batch_id: str, candidate_id: str) -> BatchRunRecord | None:
    from types import SimpleNamespace

    from fastapi import Request

    from app.application.application.runs import RunRegistry
    from app.domain.ports import OperationMode
    from app.interfaces.api.routers import applications
    from app.workers.runtime import get_runtime, request_shim

    runtime = get_runtime()
    shim = await request_shim(runtime)

    async def prepare(item: BatchRunItemRecord) -> str:
        async with runtime.uow_factory() as uow:
            assert uow.repositories is not None
            batch = await uow.repositories.batch_runs.get(
                BatchRunId(batch_id), candidate_id=CandidateId(candidate_id)
            )
            if batch is None or batch.status != BatchRunStatus.RUNNING:
                raise ValueError("Batch is no longer running")
            if batch.policy_id:
                policy = await uow.repositories.automation_policies.get_active(
                    CandidateId(candidate_id)
                )
                if policy is None or policy.id != batch.policy_id:
                    raise ValueError("Batch policy was revoked")
                job = await applications._job(uow, CandidateId(candidate_id), str(item.job_id))
                from app.application.job.filters import CompanyExclusionFilter

                if not CompanyExclusionFilter(names=policy.excluded_companies).is_satisfied_by(job):
                    raise ValueError("Employer is excluded by batch policy")
            await uow.commit()
        result = await applications.prepare_application(
            applications.PrepareRequest(
                job_id=str(item.job_id),
                mode=OperationMode.PREPARE_ONLY,
                idempotency_key=f"batch:{batch_id}:{item.job_id}",
            ),
            principal=SimpleNamespace(candidate_id=candidate_id),
            uow=uow,
            request=cast(Request, shim),
            ids=runtime.ids,
            clock=runtime.clock,
            registry=RunRegistry(),
        )
        return result.application_id

    return await execute_batch(
        batch_run_id=BatchRunId(batch_id),
        candidate_id=CandidateId(candidate_id),
        uow_factory=runtime.uow_factory,
        processor=prepare,
    )


def _prepare_batch(task: Any, batch_id: str, candidate_id: str) -> None:
    if asyncio.run(_run(batch_id, candidate_id)) is None:
        raise task.retry(countdown=5, max_retries=60)


prepare_batch: Any = celery_app.task(name=TASK_NAME, queue="applications", bind=True)(
    _prepare_batch
)
