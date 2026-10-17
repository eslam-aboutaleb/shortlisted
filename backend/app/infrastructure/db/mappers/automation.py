"""Mapping between automation database models and domain records."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import cast

from app.domain.automation.batch import (
    BatchItemStatus,
    BatchRunId,
    BatchRunItemRecord,
    BatchRunRecord,
    BatchRunStatus,
)
from app.domain.automation.policy import (
    AutoApplyMode,
    PolicyRecord,
    SalaryUnknownPolicy,
)
from app.domain.common.ids import ApplicationId, CandidateId, JobId
from app.infrastructure.db.models import (
    AutomationPolicy as AutomationPolicyModel,
)
from app.infrastructure.db.models import (
    BatchRun as BatchRunModel,
)
from app.infrastructure.db.models import (
    BatchRunItem as BatchRunItemModel,
)


def policy_to_domain(row: AutomationPolicyModel) -> PolicyRecord:
    return PolicyRecord(
        id=str(row.id),
        candidate_id=CandidateId(row.candidate_id),
        mode=AutoApplyMode(row.mode),
        roles=tuple(row.roles or []),
        locations=tuple(row.locations or []),
        seniority_levels=tuple(row.seniority_levels or []),
        remote_types=tuple(row.remote_types or []),
        source_allowlist=tuple(row.source_allowlist or []),
        excluded_domains=tuple(row.excluded_domains or []),
        excluded_companies=tuple(row.excluded_companies or []),
        min_fit_score=row.min_fit_score,
        salary_unknown_policy=SalaryUnknownPolicy(row.salary_unknown_policy),
        max_apps_per_run=row.max_apps_per_run,
        max_apps_per_day=row.max_apps_per_day,
        max_apps_per_week=row.max_apps_per_week,
        max_apps_per_employer=row.max_apps_per_employer,
        schedule=row.schedule,
        is_recurring_submit=row.is_recurring_submit,
        policy_version=row.policy_version,
        confirmed_at=row.confirmed_at,
        revoked_at=row.revoked_at,
        created_at=cast(datetime, row.created_at),
        updated_at=cast(datetime, row.updated_at),
    )


def policy_to_model(record: PolicyRecord) -> AutomationPolicyModel:
    model = AutomationPolicyModel()
    if record.id:
        model.id = uuid.UUID(record.id)
    model.candidate_id = str(record.candidate_id)
    model.mode = record.mode.value
    model.roles = list(record.roles)
    model.locations = list(record.locations)
    model.seniority_levels = list(record.seniority_levels)
    model.remote_types = list(record.remote_types)
    model.source_allowlist = list(record.source_allowlist)
    model.excluded_domains = list(record.excluded_domains)
    model.excluded_companies = list(record.excluded_companies)
    model.min_fit_score = record.min_fit_score
    model.salary_unknown_policy = record.salary_unknown_policy.value
    model.max_apps_per_run = record.max_apps_per_run
    model.max_apps_per_day = record.max_apps_per_day
    model.max_apps_per_week = record.max_apps_per_week
    model.max_apps_per_employer = record.max_apps_per_employer
    model.schedule = record.schedule
    model.is_recurring_submit = record.is_recurring_submit
    model.policy_version = record.policy_version
    model.confirmed_at = record.confirmed_at
    model.revoked_at = record.revoked_at
    return model


def batch_run_to_domain(row: BatchRunModel) -> BatchRunRecord:
    return BatchRunRecord(
        id=BatchRunId(str(row.id)),
        candidate_id=CandidateId(row.candidate_id),
        mode=AutoApplyMode(row.mode),
        job_ids=tuple(JobId(j) for j in (row.job_ids or [])),
        idempotency_key=row.idempotency_key,
        status=BatchRunStatus(row.status),
        policy_id=str(row.policy_id) if row.policy_id else None,
        total=row.total,
        succeeded=row.succeeded,
        failed=row.failed,
        skipped=row.skipped,
        uncertain=row.uncertain,
        created_at=cast(datetime, row.created_at),
        started_at=row.started_at,
        finished_at=row.finished_at,
    )


def batch_run_to_model(record: BatchRunRecord) -> BatchRunModel:
    model = BatchRunModel()
    if record.id:
        model.id = uuid.UUID(str(record.id))
    model.candidate_id = str(record.candidate_id)
    model.policy_id = uuid.UUID(record.policy_id) if record.policy_id else None
    model.mode = record.mode.value
    model.job_ids = [str(j) for j in record.job_ids]
    model.status = record.status.value
    model.total = record.total
    model.succeeded = record.succeeded
    model.failed = record.failed
    model.skipped = record.skipped
    model.uncertain = record.uncertain
    model.idempotency_key = record.idempotency_key
    model.started_at = record.started_at
    model.finished_at = record.finished_at
    return model


def batch_item_to_domain(row: BatchRunItemModel) -> BatchRunItemRecord:
    return BatchRunItemRecord(
        id=str(row.id),
        batch_run_id=BatchRunId(str(row.batch_run_id)),
        candidate_id=CandidateId(row.candidate_id),
        job_id=JobId(row.job_id),
        status=BatchItemStatus(row.status),
        application_id=ApplicationId(str(row.application_id)) if row.application_id else None,
        attempt=row.attempt,
        policy_version=row.policy_version,
        error_detail=row.error_detail,
        created_at=cast(datetime, row.created_at),
        updated_at=row.updated_at,
    )


def batch_item_to_model(record: BatchRunItemRecord) -> BatchRunItemModel:
    model = BatchRunItemModel()
    if record.id:
        model.id = uuid.UUID(record.id)
    model.batch_run_id = uuid.UUID(str(record.batch_run_id))
    model.candidate_id = str(record.candidate_id)
    model.job_id = str(record.job_id)
    model.application_id = uuid.UUID(str(record.application_id)) if record.application_id else None
    model.status = record.status.value
    model.attempt = record.attempt
    model.policy_version = record.policy_version
    model.error_detail = record.error_detail
    return model


__all__ = [
    "batch_item_to_domain",
    "batch_item_to_model",
    "batch_run_to_domain",
    "batch_run_to_model",
    "policy_to_domain",
    "policy_to_model",
]
