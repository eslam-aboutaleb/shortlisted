"""A durable interrupted submission is reconciled before another browser action."""

from app.domain.common.errors import NeedsUserActionError
from app.domain.common.ids import CandidateId, JobId
from app.domain.ports import ApplicationRecord, ApplicationStatus, UnitOfWork


def requires_reconciliation(record: ApplicationRecord) -> bool:
    return record.status in {ApplicationStatus.SUBMITTING, ApplicationStatus.SUBMISSION_UNCERTAIN}


def refuse_unreconciled_submission(record: ApplicationRecord) -> None:
    if requires_reconciliation(record):
        raise NeedsUserActionError(
            "A prior submission may have reached the employer. "
            "Reconcile its confirmation before retrying.",
            details={"application_id": str(record.id), "requires_reconciliation": True},
        )


async def refuse_unreconciled_job(
    uow: UnitOfWork, candidate_id: CandidateId, job_id: JobId
) -> None:
    """A fresh operation key cannot evade an unresolved attempt for this job."""
    for status in (ApplicationStatus.SUBMITTING, ApplicationStatus.SUBMISSION_UNCERTAIN):
        page = await uow.repositories.applications.list_by_status(
            candidate_id=candidate_id, job_id=job_id, status=status, limit=1
        )
        if page.items:
            refuse_unreconciled_submission(page.items[0])
