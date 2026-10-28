"""Transport-neutral, candidate-owned job detail reads."""

from dataclasses import dataclass

from app.application.job.listing import ListedJobs, list_filtered_jobs
from app.application.job.salary_comparison import CachedFX, SalaryComparisonPolicy
from app.domain.common.clock import Clock
from app.domain.common.errors import BlockedError, PermanentError
from app.domain.common.ids import CandidateId, JobId
from app.domain.common.pagination import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, Cursor, clamp_page_size
from app.domain.common.text_norm import JobStatus, stable_hash
from app.domain.job.interest import NotInterestedDecision
from app.domain.job.remote_eligibility import ISO_COUNTRIES, EligibilityPolicy
from app.domain.matching.ports import JobMatchRecord
from app.domain.ports import JobRecord, UnitOfWork


@dataclass(frozen=True)
class OwnedJobRead:
    record: JobRecord
    match: JobMatchRecord | None
    decision: NotInterestedDecision | None


async def read_owned_job(
    *, uow: UnitOfWork, candidate_id: CandidateId, job_id: JobId
) -> OwnedJobRead | None:
    async with uow:
        record: JobRecord | None = await uow.repositories.jobs.get(
            job_id, candidate_id=candidate_id
        )
        if record is None or record.candidate_id != candidate_id:
            return None
        match: JobMatchRecord | None = await uow.repositories.job_matches.get(job_id=record.id)
        if match is not None and (match.candidate_id != candidate_id or match.job_id != record.id):
            raise BlockedError("Stored job analysis cannot be safely read", rule="OWNERSHIP")
        decision: NotInterestedDecision | None = await uow.repositories.not_interested.get(
            record.id, candidate_id=candidate_id
        )
        await uow.commit()
    return OwnedJobRead(record, match, decision)


@dataclass(frozen=True)
class OwnedJobPage:
    listing: ListedJobs
    matches: dict[str, JobMatchRecord]
    next_cursor: str | None


async def read_owned_jobs(
    *,
    uow: UnitOfWork,
    candidate_id: CandidateId,
    fx: CachedFX,
    clock: Clock,
    status: JobStatus | None = None,
    source: str | None = None,
    search: str | None = None,
    remote_type: str | None = None,
    salary: SalaryComparisonPolicy | None = None,
    eligibility_country: str | None = None,
    eligibility_policy: EligibilityPolicy = EligibilityPolicy.ALLOW_UNKNOWN_FOR_REVIEW,
    cursor: str | None = None,
    limit: int = DEFAULT_PAGE_SIZE,
) -> OwnedJobPage:
    if eligibility_country and eligibility_country not in ISO_COUNTRIES:
        raise PermanentError("Choose a valid ISO residence country code.")
    async with uow:
        settings = await uow.repositories.settings.get(candidate_id)
        preferences, version = settings if settings else (None, 0)
        binding = stable_hash(
            str(
                (
                    candidate_id,
                    status,
                    source,
                    search,
                    remote_type,
                    salary,
                    version,
                    eligibility_country,
                    eligibility_policy,
                )
            )
        )[:24]
        position = Cursor.decode(cursor) if cursor else None
        if position and "@" in position.entity_id:
            prefix, _, entity = position.entity_id.partition("@")
            if prefix != binding:
                raise PermanentError("This cursor belongs to different job filters or settings.")
            position = Cursor(created_at=position.created_at, entity_id=entity)
        elif position and (
            salary or remote_type or search or source or status or eligibility_country
        ):
            raise PermanentError("This job cursor is missing its filter scope.")
        result = await list_filtered_jobs(
            jobs=uow.repositories.jobs,
            interests=uow.repositories.not_interested,
            candidate_id=candidate_id,
            preferences=preferences,
            status=status,
            source=source,
            search=search.strip() if search else "",
            remote_type=remote_type,
            position=position,
            limit=clamp_page_size(limit),
            salary=salary,
            eligibility_country=eligibility_country,
            eligibility_policy=eligibility_policy,
            fx=fx,
            clock=clock,
        )
        page = result.page
        matches = await _matches_for(uow, candidate_id, list(page.items))
        await uow.commit()
    next_cursor = None
    if page.next_cursor:
        token = Cursor.decode(page.next_cursor)
        next_cursor = Cursor(
            created_at=token.created_at, entity_id=f"{binding}@{token.entity_id}"
        ).encode()
    return OwnedJobPage(result, matches, next_cursor)


async def _matches_for(
    uow: UnitOfWork, candidate_id: CandidateId, records: list[JobRecord]
) -> dict[str, JobMatchRecord]:
    """The stored analyses of these jobs, by job id.

    One snapshot normally answers a whole page; a job outside it is asked for
    by id rather than reported as unscored, so a candidate holding more
    analyses than one snapshot still gets every score.
    """
    matches = uow.repositories.job_matches
    by_id = {
        str(match.job_id): match
        for match in await matches.list_for_candidate(
            candidate_id=candidate_id, limit=MAX_PAGE_SIZE
        )
    }
    for record in records:
        if str(record.id) in by_id:
            continue
        found = await matches.get(job_id=record.id)
        if found is not None:
            by_id[str(record.id)] = found
    if any(match.candidate_id != candidate_id for match in by_id.values()):
        raise BlockedError("Stored job analysis cannot be safely read", rule="OWNERSHIP")
    return by_id
