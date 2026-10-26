"""Automation and batch execution API endpoints (Plan 42)."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status

from app.domain.automation.batch import (
    BatchItemStatus,
    BatchRunId,
    BatchRunItemRecord,
    BatchRunRecord,
    BatchRunStatus,
)
from app.domain.automation.capabilities import POLICY_MODES, UNAVAILABLE_REASON, require_policy_mode
from app.domain.automation.policy import (
    AutoApplyMode,
    PolicyRecord,
    SalaryUnknownPolicy,
)
from app.domain.common.ids import CandidateId, JobId
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.queue.celery_app import celery_app
from app.interfaces.api.routers.deps import Depends_principal
from app.interfaces.api.schemas.automation import (
    AutomationPolicyCreate,
    AutomationPolicyResponse,
    BatchItemsResponse,
    BatchRunItemResponse,
    BatchRunListResponse,
    BatchRunResponse,
    BatchStartRequest,
    PolicyPreviewResponse,
)
from app.workers.batch import SUPPORTED_MODES, TASK_NAME

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/automation", tags=["automation"])


@router.get("/capabilities")
async def automation_capabilities(principal: Any = Depends_principal) -> dict[str, Any]:  # noqa: ARG001
    return {
        "policy_revision": 1,
        "supports_unattended_submission": False,
        "modes": [
            {
                "mode": mode.value,
                "available": mode in POLICY_MODES,
                "batch_available": mode in SUPPORTED_MODES,
                "reason": None if mode in POLICY_MODES else UNAVAILABLE_REASON,
                "required_setup": [],
            }
            for mode in AutoApplyMode
        ],
    }


def get_uow() -> SqlAlchemyUnitOfWork:
    return SqlAlchemyUnitOfWork()


def get_task_uow() -> Callable[[], SqlAlchemyUnitOfWork]:
    return SqlAlchemyUnitOfWork


Depends_uow = Depends(get_uow)
Depends_task_uow = Depends(get_task_uow)


def _dispatch(batch: BatchRunRecord) -> None:
    try:
        celery_app.send_task(
            TASK_NAME, args=[str(batch.id), str(batch.candidate_id)], queue="applications"
        )
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail="Batch saved but queue is unavailable; retry with the same idempotency key",
        ) from exc


def _candidate(principal: Any) -> CandidateId:
    return CandidateId(principal.candidate_id)


def _policy_to_response(record: PolicyRecord) -> AutomationPolicyResponse:
    return AutomationPolicyResponse(
        id=record.id,
        candidate_id=str(record.candidate_id),
        mode=record.mode.value,
        roles=list(record.roles),
        locations=list(record.locations),
        seniority_levels=list(record.seniority_levels),
        remote_types=list(record.remote_types),
        source_allowlist=list(record.source_allowlist),
        excluded_domains=list(record.excluded_domains),
        excluded_companies=list(record.excluded_companies),
        min_fit_score=record.min_fit_score,
        salary_unknown_policy=record.salary_unknown_policy.value,
        max_apps_per_run=record.max_apps_per_run,
        max_apps_per_day=record.max_apps_per_day,
        max_apps_per_week=record.max_apps_per_week,
        max_apps_per_employer=record.max_apps_per_employer,
        schedule=record.schedule,
        is_recurring_submit=record.is_recurring_submit,
        policy_version=record.policy_version,
        confirmed_at=record.confirmed_at,
        revoked_at=record.revoked_at,
        is_active=record.is_active,
        allows_auto_submit=record.allows_auto_submit,
        created_at=record.created_at,
    )


def _batch_to_response(record: BatchRunRecord) -> BatchRunResponse:
    return BatchRunResponse(
        id=str(record.id),
        candidate_id=str(record.candidate_id),
        mode=record.mode.value,
        status=record.status.value,
        total=record.total,
        succeeded=record.succeeded,
        failed=record.failed,
        skipped=record.skipped,
        uncertain=record.uncertain,
        created_at=record.created_at,
        started_at=record.started_at,
        finished_at=record.finished_at,
    )


@router.get(
    "/policy",
    response_model=AutomationPolicyResponse,
    summary="Get active automation policy",
)
async def get_active_policy(
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> AutomationPolicyResponse:
    candidate_id = _candidate(principal)
    async with uow:
        assert uow.repositories is not None
        policy = await uow.repositories.automation_policies.get_active(candidate_id)
        await uow.commit()
    if policy is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No active automation policy configured",
        )
    return _policy_to_response(policy)


@router.post(
    "/policy",
    response_model=AutomationPolicyResponse,
    summary="Create or update automation policy",
)
async def create_or_update_policy(
    body: AutomationPolicyCreate,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> AutomationPolicyResponse:
    candidate_id = _candidate(principal)
    mode = AutoApplyMode(body.mode)
    require_policy_mode(mode)
    if body.is_recurring_submit and mode != AutoApplyMode.AUTO_APPLY_ELIGIBLE:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="is_recurring_submit requires AUTO_APPLY_ELIGIBLE mode",
        )

    now = datetime.now(UTC)
    async with uow:
        assert uow.repositories is not None
        await uow.repositories.automation_policies.lock_candidate(candidate_id)
        existing = await uow.repositories.automation_policies.get_latest(candidate_id)
        next_version = (existing.policy_version + 1) if existing is not None else 1
        if existing is not None and existing.is_active:
            await uow.repositories.automation_policies.update(
                replace(existing, revoked_at=now, updated_at=now)
            )

        policy_record = PolicyRecord(
            id=str(uuid.uuid4()),
            candidate_id=candidate_id,
            mode=mode,
            roles=tuple(body.roles),
            locations=tuple(body.locations),
            seniority_levels=tuple(body.seniority_levels),
            remote_types=tuple(body.remote_types),
            source_allowlist=tuple(body.source_allowlist),
            excluded_domains=tuple(body.excluded_domains),
            excluded_companies=tuple(body.excluded_companies),
            min_fit_score=body.min_fit_score,
            salary_unknown_policy=SalaryUnknownPolicy(body.salary_unknown_policy),
            max_apps_per_run=body.max_apps_per_run,
            max_apps_per_day=body.max_apps_per_day,
            max_apps_per_week=body.max_apps_per_week,
            max_apps_per_employer=body.max_apps_per_employer,
            schedule=body.schedule,
            is_recurring_submit=body.is_recurring_submit,
            policy_version=next_version,
            confirmed_at=now,
            revoked_at=None,
            created_at=now,
            updated_at=now,
        )
        saved = await uow.repositories.automation_policies.create(policy_record)
        await uow.commit()

    return _policy_to_response(saved)


@router.post(
    "/policy/preview",
    response_model=PolicyPreviewResponse,
    summary="Preview effect of an automation policy",
)
async def preview_policy(
    body: AutomationPolicyCreate,
    principal: Any = Depends_principal,  # noqa: ARG001
) -> PolicyPreviewResponse:
    require_policy_mode(AutoApplyMode(body.mode))
    roles_summary = ", ".join(body.roles) if body.roles else "Any target role"
    locations_summary = ", ".join(body.locations) if body.locations else "Any location"
    summary = f"Matching {roles_summary} in {locations_summary} with score >= {body.min_fit_score}"
    return PolicyPreviewResponse(
        mode=body.mode,
        filters_summary=summary,
        sample_matching_roles=body.roles[:3] if body.roles else ["Software Engineer"],
        estimated_daily_budget=body.max_apps_per_day,
        requires_recurring_consent=(
            body.mode == "AUTO_APPLY_ELIGIBLE" and body.is_recurring_submit
        ),
    )


@router.post(
    "/policy/pause",
    response_model=AutomationPolicyResponse,
    summary="Pause scheduled runs for active policy",
)
async def pause_policy_schedule(
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> AutomationPolicyResponse:
    candidate_id = _candidate(principal)
    now = datetime.now(UTC)
    async with uow:
        assert uow.repositories is not None
        await uow.repositories.automation_policies.lock_candidate(candidate_id)
        policy = await uow.repositories.automation_policies.get_active(candidate_id)
        if policy is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No active policy to pause",
            )
        paused = PolicyRecord(
            id=policy.id,
            candidate_id=policy.candidate_id,
            mode=policy.mode,
            roles=policy.roles,
            locations=policy.locations,
            seniority_levels=policy.seniority_levels,
            remote_types=policy.remote_types,
            source_allowlist=policy.source_allowlist,
            excluded_domains=policy.excluded_domains,
            excluded_companies=policy.excluded_companies,
            min_fit_score=policy.min_fit_score,
            salary_unknown_policy=policy.salary_unknown_policy,
            max_apps_per_run=policy.max_apps_per_run,
            max_apps_per_day=policy.max_apps_per_day,
            max_apps_per_week=policy.max_apps_per_week,
            max_apps_per_employer=policy.max_apps_per_employer,
            schedule=None,
            is_recurring_submit=policy.is_recurring_submit,
            policy_version=policy.policy_version,
            confirmed_at=policy.confirmed_at,
            revoked_at=None,
            created_at=policy.created_at,
            updated_at=now,
        )
        updated = await uow.repositories.automation_policies.update(paused)
        await uow.commit()

    return _policy_to_response(updated)


@router.delete(
    "/policy/revoke",
    response_model=AutomationPolicyResponse,
    summary="Revoke active automation policy",
)
async def revoke_policy(
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> AutomationPolicyResponse:
    candidate_id = _candidate(principal)
    now = datetime.now(UTC)
    async with uow:
        assert uow.repositories is not None
        await uow.repositories.automation_policies.lock_candidate(candidate_id)
        policy = await uow.repositories.automation_policies.get_active(candidate_id)
        if policy is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No active policy to revoke",
            )
        revoked = PolicyRecord(
            id=policy.id,
            candidate_id=policy.candidate_id,
            mode=policy.mode,
            roles=policy.roles,
            locations=policy.locations,
            seniority_levels=policy.seniority_levels,
            remote_types=policy.remote_types,
            source_allowlist=policy.source_allowlist,
            excluded_domains=policy.excluded_domains,
            excluded_companies=policy.excluded_companies,
            min_fit_score=policy.min_fit_score,
            salary_unknown_policy=policy.salary_unknown_policy,
            max_apps_per_run=policy.max_apps_per_run,
            max_apps_per_day=policy.max_apps_per_day,
            max_apps_per_week=policy.max_apps_per_week,
            max_apps_per_employer=policy.max_apps_per_employer,
            schedule=policy.schedule,
            is_recurring_submit=policy.is_recurring_submit,
            policy_version=policy.policy_version,
            confirmed_at=policy.confirmed_at,
            revoked_at=now,
            created_at=policy.created_at,
            updated_at=now,
        )
        updated = await uow.repositories.automation_policies.update(revoked)
        await uow.commit()

    return _policy_to_response(updated)


@router.post(
    "/batches",
    response_model=BatchRunResponse,
    summary="Start a multi-job batch application run",
)
async def start_batch(
    body: BatchStartRequest,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    task_uow: Callable[[], SqlAlchemyUnitOfWork] = Depends_task_uow,  # noqa: ARG001
) -> BatchRunResponse:
    if AutoApplyMode(body.mode) not in SUPPORTED_MODES:
        raise HTTPException(
            status_code=422,
            detail=(
                "Only PREPARE_ONLY and REVIEW_EACH are supported; submit each "
                "application after review"
            ),
        )
    candidate_id = _candidate(principal)
    now = datetime.now(UTC)

    async with uow:
        assert uow.repositories is not None
        # Check idempotency
        existing = await uow.repositories.batch_runs.get_by_idempotency_key(
            candidate_id=candidate_id, idempotency_key=body.idempotency_key
        )
        if existing is not None:
            await uow.commit()
            if existing.status == BatchRunStatus.QUEUED:
                _dispatch(existing)
            return _batch_to_response(existing)
        for job_id in body.job_ids:
            if await uow.repositories.jobs.get(JobId(job_id), candidate_id=candidate_id) is None:
                raise HTTPException(status_code=404, detail="Job not found")
        policy = None
        if body.policy_id:
            policy = await uow.repositories.automation_policies.get_active(candidate_id)
            if policy is None or policy.id != body.policy_id:
                raise HTTPException(status_code=404, detail="Active policy not found")

        batch_id = BatchRunId(str(uuid.uuid4()))
        batch_record = BatchRunRecord(
            id=batch_id,
            candidate_id=candidate_id,
            mode=AutoApplyMode(body.mode),
            job_ids=tuple(JobId(j) for j in body.job_ids),
            idempotency_key=body.idempotency_key,
            status=BatchRunStatus.QUEUED,
            policy_id=body.policy_id,
            total=len(body.job_ids),
            succeeded=0,
            failed=0,
            skipped=0,
            uncertain=0,
            created_at=now,
            started_at=None,
            finished_at=None,
        )
        created_batch = await uow.repositories.batch_runs.create(batch_record)

        # Create child items
        for job_id_str in body.job_ids:
            item = BatchRunItemRecord(
                id=str(uuid.uuid4()),
                batch_run_id=batch_id,
                candidate_id=candidate_id,
                job_id=JobId(job_id_str),
                status=BatchItemStatus.QUEUED,
                application_id=None,
                attempt=0,
                policy_version=policy.policy_version if policy is not None else 1,
                error_detail=None,
                created_at=now,
                updated_at=now,
            )
            await uow.repositories.batch_runs.create_item(item)

        await uow.commit()

    _dispatch(created_batch)

    return _batch_to_response(created_batch)


@router.get(
    "/batches",
    response_model=BatchRunListResponse,
    summary="List candidate batch runs",
)
async def list_batches(
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    limit: int = 20,
) -> BatchRunListResponse:
    candidate_id = _candidate(principal)
    async with uow:
        assert uow.repositories is not None
        batches = await uow.repositories.batch_runs.list_for_candidate(candidate_id, limit=limit)
        await uow.commit()
    return BatchRunListResponse(items=[_batch_to_response(b) for b in batches])


@router.get(
    "/batches/{batch_id}",
    response_model=BatchRunResponse,
    summary="Get single batch run",
)
async def get_batch(
    batch_id: str,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> BatchRunResponse:
    candidate_id = _candidate(principal)
    async with uow:
        assert uow.repositories is not None
        batch = await uow.repositories.batch_runs.get(
            BatchRunId(batch_id), candidate_id=candidate_id
        )
        await uow.commit()
    if batch is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Batch run not found",
        )
    return _batch_to_response(batch)


@router.get(
    "/batches/{batch_id}/items",
    response_model=BatchItemsResponse,
    summary="Get items in a batch run",
)
async def get_batch_items(
    batch_id: str,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> BatchItemsResponse:
    candidate_id = _candidate(principal)
    async with uow:
        assert uow.repositories is not None
        batch = await uow.repositories.batch_runs.get(
            BatchRunId(batch_id), candidate_id=candidate_id
        )
        if batch is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Batch run not found",
            )
        items = await uow.repositories.batch_runs.list_items(BatchRunId(batch_id))
        await uow.commit()

    return BatchItemsResponse(
        items=[
            BatchRunItemResponse(
                id=item.id,
                batch_run_id=str(item.batch_run_id),
                candidate_id=str(item.candidate_id),
                job_id=str(item.job_id),
                application_id=str(item.application_id) if item.application_id else None,
                status=item.status.value,
                attempt=item.attempt,
                policy_version=item.policy_version,
                error_detail=item.error_detail,
                created_at=item.created_at,
            )
            for item in items
        ]
    )


@router.post(
    "/batches/{batch_id}/pause",
    response_model=BatchRunResponse,
    summary="Pause a running batch",
)
async def pause_batch(
    batch_id: str,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> BatchRunResponse:
    candidate_id = _candidate(principal)
    async with uow:
        assert uow.repositories is not None
        batch = await uow.repositories.batch_runs.get(
            BatchRunId(batch_id), candidate_id=candidate_id
        )
        if batch is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Batch run not found",
            )
        if batch.status not in {BatchRunStatus.QUEUED, BatchRunStatus.RUNNING}:
            raise HTTPException(
                status_code=409, detail="Only queued or running batches can be paused"
            )
        paused = BatchRunRecord(
            id=batch.id,
            candidate_id=batch.candidate_id,
            mode=batch.mode,
            job_ids=batch.job_ids,
            idempotency_key=batch.idempotency_key,
            status=BatchRunStatus.PAUSED,
            policy_id=batch.policy_id,
            total=batch.total,
            succeeded=batch.succeeded,
            failed=batch.failed,
            skipped=batch.skipped,
            uncertain=batch.uncertain,
            created_at=batch.created_at,
            started_at=batch.started_at,
            finished_at=batch.finished_at,
        )
        updated = await uow.repositories.batch_runs.update(paused)
        await uow.commit()
    return _batch_to_response(updated)


@router.post(
    "/batches/{batch_id}/cancel",
    response_model=BatchRunResponse,
    summary="Cancel a batch run",
)
async def cancel_batch(
    batch_id: str,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> BatchRunResponse:
    candidate_id = _candidate(principal)
    now = datetime.now(UTC)
    async with uow:
        assert uow.repositories is not None
        batch = await uow.repositories.batch_runs.get(
            BatchRunId(batch_id), candidate_id=candidate_id
        )
        if batch is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Batch run not found",
            )
        if batch.status in {
            BatchRunStatus.COMPLETED,
            BatchRunStatus.CANCELLED,
            BatchRunStatus.FAILED,
        }:
            return _batch_to_response(batch)
        cancelled = BatchRunRecord(
            id=batch.id,
            candidate_id=batch.candidate_id,
            mode=batch.mode,
            job_ids=batch.job_ids,
            idempotency_key=batch.idempotency_key,
            status=BatchRunStatus.CANCELLED,
            policy_id=batch.policy_id,
            total=batch.total,
            succeeded=batch.succeeded,
            failed=batch.failed,
            skipped=batch.skipped,
            uncertain=batch.uncertain,
            created_at=batch.created_at,
            started_at=batch.started_at,
            finished_at=now,
        )
        updated = await uow.repositories.batch_runs.update(cancelled)

        # Cancel any QUEUED items
        items = await uow.repositories.batch_runs.list_items(BatchRunId(batch_id))
        for item in items:
            if item.status == BatchItemStatus.QUEUED:
                item_cancelled = BatchRunItemRecord(
                    id=item.id,
                    batch_run_id=item.batch_run_id,
                    candidate_id=item.candidate_id,
                    job_id=item.job_id,
                    status=BatchItemStatus.CANCELLED,
                    application_id=item.application_id,
                    attempt=item.attempt,
                    policy_version=item.policy_version,
                    error_detail="Cancelled before execution",
                    created_at=item.created_at,
                    updated_at=now,
                )
                await uow.repositories.batch_runs.update_item(item_cancelled)

        await uow.commit()
    return _batch_to_response(updated)


@router.post(
    "/batches/{batch_id}/resume",
    response_model=BatchRunResponse,
    summary="Resume a paused batch",
)
async def resume_batch(
    batch_id: str,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    task_uow: Callable[[], SqlAlchemyUnitOfWork] = Depends_task_uow,  # noqa: ARG001
) -> BatchRunResponse:
    candidate_id = _candidate(principal)
    async with uow:
        assert uow.repositories is not None
        batch = await uow.repositories.batch_runs.get(
            BatchRunId(batch_id), candidate_id=candidate_id
        )
        if batch is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Batch run not found",
            )
        if batch.mode not in SUPPORTED_MODES:
            require_policy_mode(batch.mode)
            raise HTTPException(status_code=422, detail=UNAVAILABLE_REASON)
        if batch.policy_id:
            active = await uow.repositories.automation_policies.get_active(candidate_id)
            if active is None or active.id != batch.policy_id:
                raise HTTPException(status_code=409, detail="The policy was changed or revoked.")
        if batch.status != BatchRunStatus.PAUSED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot resume batch with status {batch.status.value}",
            )
        resumed = BatchRunRecord(
            id=batch.id,
            candidate_id=batch.candidate_id,
            mode=batch.mode,
            job_ids=batch.job_ids,
            idempotency_key=batch.idempotency_key,
            status=BatchRunStatus.QUEUED,
            policy_id=batch.policy_id,
            total=batch.total,
            succeeded=batch.succeeded,
            failed=batch.failed,
            skipped=batch.skipped,
            uncertain=batch.uncertain,
            created_at=batch.created_at,
            started_at=batch.started_at,
            finished_at=None,
        )
        updated = await uow.repositories.batch_runs.update(resumed)
        await uow.commit()

    _dispatch(updated)

    return _batch_to_response(updated)


__all__ = ["router"]
