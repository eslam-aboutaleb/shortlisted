"""Bounded external projections of shared, owned application reads."""

from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit
from uuid import UUID

from app.application.capabilities.external import ErrorCode, ToolError, truncate_text
from app.application.job.read import read_owned_job, read_owned_jobs
from app.application.job.salary_comparison import CachedFX
from app.domain.common.clock import SystemClock
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, FactId, JobId
from app.domain.common.pagination import Cursor
from app.domain.common.text_norm import stable_hash
from app.domain.ports import ApplicationRecord, JobRecord, UnitOfWork

_SECRET_QUERY_KEYS = frozenset({"token", "access_token", "api_key", "key", "password", "secret"})


def public_job(record: JobRecord) -> dict[str, Any]:
    url = urlsplit(record.url)
    public_url = None
    if url.scheme in {"http", "https"} and url.hostname and not url.username and not url.password:
        public_url = urlunsplit(
            (
                url.scheme,
                url.netloc,
                url.path,
                urlencode(
                    [
                        (key, value)
                        for key, value in parse_qsl(url.query)
                        if key.casefold() not in _SECRET_QUERY_KEYS
                    ]
                ),
                "",
            )
        )[:2048]
    salary = record.salary.original if record.salary else None
    return {
        "id": str(record.id),
        "title": truncate_text(record.title, 300)[0],
        "company": truncate_text(record.company, 200)[0],
        "source": record.source[:100],
        "url": public_url,
        "status": record.status.value,
        "remote_type": record.remote_type,
        "location": [value[:200] for value in record.location[:20]],
        "discovered_at": record.discovered_at.isoformat(),
        "salary": {
            "min": str(salary.min.amount) if salary.min else None,
            "max": str(salary.max.amount) if salary.max else None,
            "currency": salary.currency,
            "period": salary.period.value,
        }
        if salary
        else None,
    }


async def get_external_job(
    *, uow: UnitOfWork, candidate_id: CandidateId, job_id: JobId
) -> dict[str, Any]:
    found = await read_owned_job(uow=uow, candidate_id=candidate_id, job_id=job_id)
    if found is None:
        raise ToolError(ErrorCode.NOT_FOUND, "No such job.")
    record = found.record
    description, clipped = truncate_text(record.description_text)
    return {
        "job": public_job(record),
        "untrusted_content": {
            "description": description,
            "requirements": [value[:500] for value in record.requirements[:50]],
            "skills": [value[:100] for value in record.skills[:50]],
        },
        "untrusted_fields": ["untrusted_content", "job.title", "job.company"],
        "truncated": clipped,
    }


async def list_external_jobs(
    *,
    uow: UnitOfWork,
    candidate_id: CandidateId,
    search: str | None = None,
    cursor: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    found = await read_owned_jobs(
        uow=uow,
        candidate_id=candidate_id,
        search=search,
        cursor=cursor,
        limit=limit,
        fx=CachedFX(None),
        clock=SystemClock(),
    )
    return {
        "jobs": [public_job(record) for record in found.listing.page.items],
        "next_cursor": found.next_cursor,
        "has_more": found.listing.page.has_more,
        "untrusted_fields": ["jobs"],
    }


def application_review_url(base_url: str, application_id: str) -> str | None:
    try:
        base = urlsplit(base_url)
        if (
            base.scheme not in {"http", "https"}
            or not base.hostname
            or base.username
            or base.password
            or base.query
            or base.fragment
            or len(base_url) > 1800
        ):
            return None
        return urlunsplit(
            (
                base.scheme,
                base.netloc,
                base.path.rstrip("/") + "/applications/" + quote(application_id, safe=""),
                "",
                "",
            )
        )
    except ValueError:
        return None


def application_progress(record: ApplicationRecord) -> dict[str, Any]:
    uncertain = record.status.value in {"SUBMITTING", "SUBMISSION_UNCERTAIN"}
    confirmed = (
        record.status.value == "SUBMITTED"
        and record.submitted_at is not None
        and bool(record.confirmation_evidence)
    )
    stage = (
        "submitted_confirmed"
        if confirmed
        else "reconciliation_required"
        if uncertain or record.status.value == "SUBMITTED"
        else "filled_not_submitted"
        if record.status.value == "DRY_RUN_COMPLETED"
        else "prepared_for_review"
        if record.status.value == "READY_FOR_REVIEW"
        else "in_progress"
    )
    return {
        "stage": stage,
        "submission_confirmed": confirmed,
        "requires_reconciliation": stage == "reconciliation_required",
        "automatic_retry_allowed": stage != "reconciliation_required" and not confirmed,
        "is_submission_authorization": False,
    }


def public_application(record: ApplicationRecord, *, ui_base_url: str) -> dict[str, Any]:
    return {
        "id": str(record.id),
        "job_id": str(record.job_id),
        "status": record.status.value,
        "progress": application_progress(record),
        "job_title": truncate_text(record.job_title, 300)[0],
        "company": truncate_text(record.company, 200)[0],
        "created_at": record.created_at.isoformat(),
        "updated_at": record.updated_at.isoformat(),
        "submitted_at": record.submitted_at.isoformat() if record.submitted_at else None,
        "review_url": application_review_url(ui_base_url, str(record.id)),
        "untrusted_fields": ["job_title", "company"],
    }


async def get_external_profile(
    *, uow: UnitOfWork, candidate_id: CandidateId, limit: int = 25, cursor: str | None = None
) -> dict[str, Any]:
    """Return approved evidence references/categories, never CV or contact text."""
    if not 1 <= limit <= 50:
        raise ToolError(ErrorCode.INVALID_ARGUMENTS, "Choose a profile limit between 1 and 50.")
    binding = stable_hash(str(candidate_id), "profile:read")[:24]
    after = None
    try:
        if cursor:
            position = Cursor.decode(cursor)
            prefix, separator, identity = position.entity_id.partition("@")
            if not separator or prefix != binding:
                raise ValueError("Different profile cursor scope")
            after = FactId(str(UUID(identity)))
    except (ValueError, PermanentError) as exc:
        raise ToolError(ErrorCode.INVALID_ARGUMENTS, "Invalid profile cursor.") from exc
    async with uow:
        references = await uow.repositories.career_facts.list_approved_references(
            candidate_id=candidate_id,
            after=after,
            limit=limit + 1,
        )
    more = len(references) > limit
    visible = references[:limit]
    return {
        "facts": [
            {"id": str(identity), "category": category.value} for identity, category in visible
        ],
        "has_more": more,
        "next_cursor": Cursor(
            created_at=datetime(1970, 1, 1, tzinfo=UTC),
            entity_id=f"{binding}@{visible[-1][0]}",
        ).encode()
        if more
        else None,
        "privacy": "Fact references only; contact details, free text and raw CV are omitted.",
    }
