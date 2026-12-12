"""Domain <-> ORM mappers for the application aggregate.

The `ApplicationRecord` is the persistence boundary's shape; the
`Application` model is the row's shape. The two differ in id
representation (opaque `str` NewTypes vs UUID columns) and in
nothing else, so the mapper is the only place the conversion
happens - a schema drift shows up here as a type error rather
than as silent data loss.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import cast

from app.domain.application.listing import confirmation_time
from app.domain.common.ids import ApplicationId, CandidateId, JobId
from app.domain.ports import (
    ApplicationRecord,
    ApplicationStatus,
    OperationMode,
)
from app.infrastructure.db.models import Application as ApplicationModel


def application_to_model(record: ApplicationRecord) -> ApplicationModel:
    """A domain record as a row. Timestamps are the record's own."""
    return ApplicationModel(
        id=uuid.UUID(str(record.id)),
        candidate_id=str(record.candidate_id),
        job_id=uuid.UUID(str(record.job_id)),
        status=record.status.value,
        mode=record.mode.value,
        idempotency_key=record.idempotency_key,
        attempt=record.attempt,
        submission_token=record.submission_token,
        blocked_reason=record.blocked_reason,
        submitted_at=record.submitted_at,
        confirmation_evidence=dict(record.confirmation_evidence)
        if record.confirmation_evidence
        else None,
        confirmation_reference=record.confirmation_ref,
        status_changed_at=record.status_changed_at,
        plan_snapshot=dict(record.plan_snapshot) if record.plan_snapshot else None,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def application_to_domain(row: ApplicationModel) -> ApplicationRecord:
    """A row as a domain record."""
    return ApplicationRecord(
        id=ApplicationId(str(row.id)),
        candidate_id=CandidateId(row.candidate_id),
        job_id=JobId(str(row.job_id)),
        status=ApplicationStatus(row.status),
        mode=OperationMode(row.mode),
        idempotency_key=row.idempotency_key,
        attempt=row.attempt,
        submission_token=row.submission_token,
        created_at=cast(datetime, row.created_at),
        updated_at=cast(datetime, row.updated_at),
        blocked_reason=row.blocked_reason,
        submitted_at=confirmation_time(row.confirmation_evidence)
        if row.status == "SUBMITTED"
        else None,
        confirmation_ref=row.confirmation_reference,
        confirmation_evidence=row.confirmation_evidence,
        status_changed_at=row.status_changed_at,
        plan_snapshot=row.plan_snapshot,
    )


__all__ = ["application_to_domain", "application_to_model"]
