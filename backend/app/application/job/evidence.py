"""Refresh through an existing source adapter; never promote search snippets to verification."""

import asyncio
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from app.application.job.discovery import normalize_raw_job
from app.domain.common.clock import IdGenerator
from app.domain.common.errors import PermanentError
from app.domain.common.text_norm import stable_hash
from app.domain.job.canonical_keys import canonical_url_key
from app.domain.job.company import company_key
from app.domain.job.evidence import geographic_evidence
from app.domain.job.job import Job
from app.domain.ports import JobSource

EVIDENCE_KEY = "agent_listing_evidence"


@dataclass(frozen=True, slots=True)
class RefreshedListing:
    job: Job
    evidence: dict[str, Any]


async def refresh_listing(
    job: Job,
    *,
    source: JobSource | None,
    country: str | None,
    now: datetime,
    ids: IdGenerator,
    timeout_seconds: float = 3,
    listing_is_current: bool = False,
) -> RefreshedListing:
    """Refresh `job` through its source.

    `listing_is_current` says the posting was read from the employer's own board
    moments ago and already carries its full text, so a second fetch would tell
    nothing new: it is recorded as refreshed without a request.
    """
    current = job
    status = "unknown"
    error: str | None = None
    try:
        if listing_is_current:
            status = "refreshed"
        elif source is not None:
            async with asyncio.timeout(timeout_seconds):
                if await source.is_configured():
                    raw = await source.get_job(job.job_url)
                    detailed = normalize_raw_job(raw, id_generator=ids)
                    same = (
                        raw.source == job.source
                        and raw.external_id == job.source_job_id
                        and canonical_url_key(raw.url) == canonical_url_key(job.job_url)
                        and company_key(raw.company_raw) == company_key(job.company)
                        and raw.title.casefold().strip() == job.title.casefold().strip()
                    )
                    if same:
                        current = replace(detailed, id=job.id, fingerprint=job.fingerprint)
                        status = "refreshed"
                    else:
                        status = "identity_changed"
    except PermanentError as exc:
        # A schema/unsupported error is not evidence that a posting closed.
        status = "closed" if exc.details.get("status") in {404, 410} else "unknown"
        error = type(exc).__name__
    except Exception as exc:
        error = type(exc).__name__
    geography = geographic_evidence(
        current, country=country, checked_at=now, details_verified=status == "refreshed"
    )
    previous = job.raw_source_data.get(EVIDENCE_KEY)
    previous_changed = isinstance(previous, dict) and bool(previous.get("content_changed"))
    evidence = {
        "version": 2,
        "status": status,
        "source": job.source,
        "url": job.job_url,
        "checked_at": now.isoformat(),
        "error_type": error,
        "content_hash": stable_hash(current.description) if status == "refreshed" else None,
        "content_changed": previous_changed
        or (status == "refreshed" and current.description != job.description),
        "excerpt": current.description[:1500] if status == "refreshed" else "",
        "geographic_eligibility": geography.to_dict(),
        "remote_eligibility": geography.remote_eligibility,
        "salary": {
            "kind": "advertised" if status == "refreshed" and current.salary else "unknown",
            "value": current.salary.to_dict() if status == "refreshed" and current.salary else None,
            "gross_net_basis": "unknown",
        },
    }
    # The namespace is written here even if a source supplied an identically
    # named key. Upstream text/metadata cannot attest to its own verification.
    current = replace(
        current,
        raw_source_data={
            **{
                key: value
                for key, value in current.raw_source_data.items()
                if key != "agent_search_review"
            },
            EVIDENCE_KEY: evidence,
        },
    )
    return RefreshedListing(current, evidence)
