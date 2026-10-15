"""Mapping between `job_not_interested` rows and the domain decision.

The row has one thing the domain decision does not - the surrogate
`id` - and keeps one thing under another name: `decided_at` is the row's
`created_at`, because the store stamps the decision and the caller does
not. The conversion is written out rather than derived so a column
rename cannot silently re-point a decision at the wrong instant.
"""

from __future__ import annotations

from datetime import datetime
from typing import cast

from app.domain.common.ids import CandidateId, JobId
from app.domain.job.interest import NotInterestedDecision
from app.infrastructure.db.models import JobNotInterested as JobNotInterestedModel


def model_to_decision(row: JobNotInterestedModel) -> NotInterestedDecision:
    """A stored row as the domain's decision."""
    return NotInterestedDecision(
        candidate_id=CandidateId(row.candidate_id),
        job_id=JobId(str(row.job_id)),
        reason=row.reason,
        # Non-nullable in the schema and stamped by the database, so the
        # cast is the column's own guarantee rather than a hope.
        decided_at=cast("datetime | None", row.created_at),
    )


__all__ = ["model_to_decision"]
