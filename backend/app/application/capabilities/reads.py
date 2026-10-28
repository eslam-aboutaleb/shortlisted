"""Bounded external projections of shared, owned application reads."""

from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from app.application.capabilities.external import ErrorCode, ToolError, truncate_text
from app.application.job.read import read_owned_job, read_owned_jobs
from app.application.job.salary_comparison import CachedFX
from app.domain.common.clock import SystemClock
from app.domain.common.ids import CandidateId, JobId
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


def public_application(record: ApplicationRecord, *, ui_base_url: str) -> dict[str, Any]:
    return {
        "id": str(record.id),
        "job_id": str(record.job_id),
        "status": record.status.value,
        "job_title": truncate_text(record.job_title, 300)[0],
        "company": truncate_text(record.company, 200)[0],
        "created_at": record.created_at.isoformat(),
        "updated_at": record.updated_at.isoformat(),
        "submitted_at": record.submitted_at.isoformat() if record.submitted_at else None,
        "review_url": application_review_url(ui_base_url, str(record.id)),
        "untrusted_fields": ["job_title", "company"],
    }
