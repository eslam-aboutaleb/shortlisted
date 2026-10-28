"""Transport-neutral, candidate-owned job detail reads."""

from dataclasses import dataclass

from app.domain.common.errors import BlockedError
from app.domain.common.ids import CandidateId, JobId
from app.domain.job.interest import NotInterestedDecision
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
