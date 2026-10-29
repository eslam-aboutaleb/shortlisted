"""Candidate-owned application list queries shared by all interface adapters."""

from typing import Literal

from app.domain.common.errors import PermanentError
from app.domain.common.ids import ApplicationId, CandidateId, JobId
from app.domain.common.pagination import DEFAULT_PAGE_SIZE, Cursor, Page, clamp_page_size
from app.domain.common.text_norm import stable_hash
from app.domain.ports import ApplicationRecord, ApplicationRepository, ApplicationStatus, UnitOfWork


async def read_owned_applications(
    *,
    uow: UnitOfWork,
    candidate_id: CandidateId,
    cursor: str | None = None,
    limit: int = DEFAULT_PAGE_SIZE,
    sort: Literal["attention", "activity", "submitted"] = "attention",
    status: ApplicationStatus | None = None,
    job_id: JobId | None = None,
    company: str | None = None,
) -> Page[ApplicationRecord]:
    binding = stable_hash(f"{candidate_id}|{status}|{job_id}|{company}|{sort}")[:24]
    position = Cursor.decode(cursor) if cursor else None
    if position:
        prefix, separator, entity = position.entity_id.partition("@")
        if not separator or prefix != binding:
            raise PermanentError("This cursor belongs to different application filters.")
        position = Cursor(created_at=position.created_at, entity_id=entity)
    async with uow:
        if (
            job_id
            and await uow.repositories.jobs.get(JobId(str(job_id)), candidate_id=candidate_id)
            is None
        ):
            return Page(items=[], next_cursor=None, has_more=False)
        page = await uow.repositories.applications.list_by_status(
            candidate_id=candidate_id,
            status=status,
            sort=sort,
            job_id=job_id,
            company=company,
            cursor=position,
            limit=clamp_page_size(limit),
        )
        await uow.commit()
    return Page(
        items=page.items,
        next_cursor=(
            Cursor(
                created_at=Cursor.decode(page.next_cursor).created_at,
                entity_id=f"{binding}@{Cursor.decode(page.next_cursor).entity_id}",
            ).encode()
            if page.next_cursor
            else None
        ),
        has_more=page.has_more,
    )


async def get_owned_application(
    *, repository: ApplicationRepository, candidate_id: CandidateId, application_id: ApplicationId
) -> ApplicationRecord | None:
    record = await repository.get(application_id, candidate_id=candidate_id)
    return record if record is not None and record.candidate_id == candidate_id else None
