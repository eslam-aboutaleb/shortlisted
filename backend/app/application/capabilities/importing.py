"""Import one job posting from a pasted URL (spec §11, §24).

Discovery only finds postings on boards a deployment names. A
candidate, or an agent working for one, often holds one link
instead. This stores that single posting as a normal job so every
later tool (`get_job`, `verify_job`, `screen_jobs`, rating,
application) works on it.

The caller supplies the fetched `RawJob`; this module decides
whether it is fit to store and stores it. It refuses, rather than
stores, a posting with no readable description: a JavaScript-only
page yields a title and nothing else, and screening or rating a
job on its title alone would look like an answer and not be one.
"""

from __future__ import annotations

from typing import Any, Final

from app.application.capabilities.reads import public_job
from app.application.job.discovery import normalize_raw_job
from app.domain.common.clock import SystemClock, UuidGenerator
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId
from app.domain.ports import RawJob, UnitOfWork

#: Shorter than this is a stub page, not a posting.
MIN_DESCRIPTION_CHARS: Final = 200


async def import_job(
    *,
    uow: UnitOfWork,
    candidate_id: CandidateId,
    raw: RawJob,
) -> dict[str, Any]:
    """Store `raw` as the candidate's job and describe what was stored."""
    job = normalize_raw_job(raw, id_generator=UuidGenerator())
    if len(job.description.strip()) < MIN_DESCRIPTION_CHARS:
        raise PermanentError(
            "The page gave a title but no readable job description "
            f"({len(job.description.strip())} characters), so nothing was saved. "
            "It is probably built with JavaScript. Use a job board link this server can "
            "read, or paste the description another way."
        )
    assert uow.repositories is not None
    stored = await uow.repositories.job_store.save_discovered(
        candidate_id=candidate_id,
        jobs=[job],
        discovered_at=SystemClock().now(),
    )
    await uow.commit()
    record = stored[0]
    return {
        "job": public_job(record),
        "source": raw.source,
        "description_chars": len(job.description),
        "stated_requirements": len(job.requirements),
        "company_is_account_slug": raw.source == "workable",
        "untrusted_fields": ["job.title", "job.company"],
        "next_step": (
            "Call screen_jobs with this job id for a quick keyword screen, or "
            "get_rating_task for a full judgement, or verify_job to check it is still open."
        ),
        "submitted": False,
    }
