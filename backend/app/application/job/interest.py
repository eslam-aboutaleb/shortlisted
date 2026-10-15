"""The candidate's "not interested" decision, as use cases (plan 41, B).

Two writes and one read, and the boundaries between them are the point.

**A write never touches the posting.** The job row is resolved by the
caller first - so a job that is not the candidate's is refused before
anything is written - and these use cases then write only to the
decision store. `jobs.status` is the pipeline's column and this module
has no call that could reach it, which is what keeps an employer's
posting unchanged by a candidate's decision.

**Undo is exact and never a failure.** Clearing a decision that was
never made reports `False` rather than raising, because the endpoint is
a toggle a UI may fire twice, exactly like the shortlist.

**The read is a filter, not a fetch.** A listing asks which of the
postings it already read the candidate dismissed, so the answer is
bounded by the page the caller holds.
"""

from __future__ import annotations

from collections.abc import Iterable

from app.domain.common.ids import CandidateId, JobId
from app.domain.job.interest import NotInterestedDecision, normalize_reason
from app.domain.ports import UnitOfWork


async def record_not_interested(
    *,
    uow: UnitOfWork,
    candidate_id: CandidateId,
    job_id: JobId,
    reason: str | None,
) -> NotInterestedDecision:
    """Record the candidate's decision for one of their own postings.

    A blank reason is stored as no reason at all, and a decision that
    already exists is replaced rather than duplicated, so marking twice
    is one stored decision with the instant the candidate first made up
    their mind.
    """
    decision = NotInterestedDecision(
        candidate_id=candidate_id,
        job_id=job_id,
        reason=normalize_reason(reason),
    )
    stored: NotInterestedDecision = await uow.repositories.not_interested.mark(decision)
    await uow.commit()
    return stored


async def clear_not_interested(
    *,
    uow: UnitOfWork,
    candidate_id: CandidateId,
    job_id: JobId,
) -> bool:
    """Remove the decision. False when there was none, which is not an error."""
    removed: bool = await uow.repositories.not_interested.unmark(job_id, candidate_id=candidate_id)
    await uow.commit()
    return removed


async def dismissed_job_ids(
    *,
    uow: UnitOfWork,
    candidate_id: CandidateId,
    job_ids: Iterable[JobId],
) -> frozenset[JobId]:
    """Which of these postings the candidate has dismissed.

    Commits nothing: a read must not open a write transaction it has no
    intention of committing.
    """
    marked: frozenset[JobId] = await uow.repositories.not_interested.marked_job_ids(
        candidate_id, list(job_ids)
    )
    return marked


__all__ = ["clear_not_interested", "dismissed_job_ids", "record_not_interested"]
