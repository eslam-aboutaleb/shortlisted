"""Actionable work is a projection of current persisted state, never an SSE event."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from urllib.parse import quote

from app.domain.common.text_norm import stable_hash

WorkKind = Literal[
    "NEEDS_ANSWER",
    "REQUIRES_BROWSER_TAKEOVER",
    "REVIEW_READY",
    "SUBMISSION_UNCERTAIN",
    "RUN_FAILED",
]


@dataclass(frozen=True, slots=True)
class WorkContext:
    candidate_id: str
    application_id: str
    job_id: str
    status: str
    mode: str
    observed_at: datetime
    company: str | None = None
    job_title: str | None = None
    run_id: str | None = None
    unanswered_fields: tuple[str, ...] = ()
    checkpoint_phase: str | None = None
    interrupt_reason: str | None = None
    confirmation_verified: bool = False


@dataclass(frozen=True, slots=True)
class ActionableWorkItem:
    id: str
    kind: WorkKind
    run_id: str | None
    job_id: str
    application_id: str
    status: Literal["open"]
    required_actor: Literal["CANDIDATE"]
    action_url: str
    created_at: datetime
    reason_code: str
    company: str | None
    job_title: str | None


def project_work_item(context: WorkContext) -> ActionableWorkItem | None:
    kind: WorkKind
    suffix = "/review"
    reason = context.status.lower()
    if context.status == "SUBMITTED" and context.confirmation_verified:
        return None
    if context.status in {
        "DRY_RUN_COMPLETED",
        "USER_DECLINED",
        "SKIPPED",
        "REJECTED",
        "DUPLICATE",
        "EXPIRED",
    }:
        return None
    if context.status in {"SUBMISSION_UNCERTAIN", "SUBMITTED"}:
        kind, reason = "SUBMISSION_UNCERTAIN", "confirmation_not_verified"
    elif context.status in {"FAILED", "BLOCKED"}:
        kind = "RUN_FAILED"
    elif context.unanswered_fields:
        kind, reason = "NEEDS_ANSWER", "unanswered_required_field"
        suffix += "?field_id=" + quote(sorted(context.unanswered_fields)[0], safe="")
    elif context.checkpoint_phase == "PAUSED":
        kind, reason, suffix = (
            "REQUIRES_BROWSER_TAKEOVER",
            context.interrupt_reason or "paused_checkpoint",
            "/browser",
        )
    elif context.status == "READY_FOR_REVIEW":
        kind = "REVIEW_READY"
    else:
        return None
    version = stable_hash(
        str(
            (
                context.candidate_id,
                context.application_id,
                kind,
                reason,
                sorted(context.unanswered_fields),
            )
        )
    )
    return ActionableWorkItem(
        id=version,
        kind=kind,
        run_id=context.run_id,
        job_id=context.job_id,
        application_id=context.application_id,
        status="open",
        required_actor="CANDIDATE",
        action_url=f"/applications/{quote(context.application_id, safe='')}" + suffix,
        created_at=context.observed_at,
        reason_code=reason,
        company=context.company,
        job_title=context.job_title,
    )
