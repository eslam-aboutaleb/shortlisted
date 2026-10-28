"""Prepare-only orchestration shared by web requests and durable external commands."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from app.application.application.execute import (
    ExecutionRequest,
    StartApplicationUseCase,
    StartOutcome,
)
from app.application.application.plans import persist_application_plan
from app.application.application.policy import (
    enforce_listing_availability,
    enforce_saved_exclusions,
)
from app.application.job.records import record_to_job
from app.domain.common.clock import Clock, IdGenerator
from app.domain.common.errors import NeedsUserActionError, PermanentError
from app.domain.common.ids import ApplicationId, CandidateId, JobId, ResumeId, SessionId
from app.domain.job.job import Job
from app.domain.ports import (
    ApplicationRecord,
    ApplicationStatus,
    JobRecord,
    OperationMode,
    UnitOfWork,
)
from app.domain.resume import to_selection_resume

EngineFactory = Callable[[UnitOfWork, Job, CandidateId], Awaitable[Any]]
ListingRefresh = Callable[[JobRecord, UnitOfWork], Awaitable[JobRecord]]


@dataclass(frozen=True)
class PreparedApplication:
    record: ApplicationRecord
    outcome: StartOutcome | None


async def prepare_owned_application(
    *,
    uow: UnitOfWork,
    candidate_id: CandidateId,
    job_id: JobId,
    application_id: ApplicationId,
    idempotency_key: str,
    ids: IdGenerator,
    clock: Clock,
    engine_factory: EngineFactory,
    refresh: ListingRefresh | None = None,
    user_answers: dict[str, str] | None = None,
    resume_id: ResumeId | None = None,
) -> PreparedApplication:
    async with uow:
        stored: JobRecord | None = await uow.repositories.jobs.get(
            job_id, candidate_id=candidate_id
        )
        if stored is None:
            raise PermanentError("The owned job was not found.")
        if resume_id is not None:
            document = await uow.repositories.resumes.get(resume_id, candidate_id=candidate_id)
            if document is None:
                raise PermanentError("The owned resume was not found.")
            documents = [document]
        else:
            documents = await uow.repositories.resumes.list_for_candidate(candidate_id=candidate_id)
        job = record_to_job(stored)
        await enforce_saved_exclusions(job, candidate_id=candidate_id, uow=uow)
        if refresh is not None:
            stored = await refresh(stored, uow)
            job = record_to_job(stored)
        try:
            await enforce_saved_exclusions(job, candidate_id=candidate_id, uow=uow)
            enforce_listing_availability(job)
        except NeedsUserActionError:
            await uow.commit()
            raise
        previous: (
            ApplicationRecord | None
        ) = await uow.repositories.applications.get_by_idempotency_key(
            candidate_id=candidate_id,
            idempotency_key=idempotency_key,
        )
        if previous is not None:
            if previous.job_id != job_id:
                raise PermanentError("This preparation key belongs to a different job.")
            return PreparedApplication(previous, None)
        now = clock.now()
        record = ApplicationRecord(
            id=application_id,
            candidate_id=candidate_id,
            job_id=job_id,
            status=ApplicationStatus.DISCOVERED,
            mode=OperationMode.PREPARE_ONLY,
            idempotency_key=idempotency_key,
            attempt=1,
            submission_token=ids.new_id(),
            created_at=now,
            updated_at=now,
        )
        await uow.repositories.applications.create(record)
        engine = await engine_factory(uow, job, candidate_id)
        outcome = await StartApplicationUseCase(engine).execute(
            ExecutionRequest(
                application_id=record.id,
                candidate_id=candidate_id,
                job_id=job_id,
                session_id=SessionId(ids.new_id()),
                job=job,
                url=job.apply_url or job.job_url,
                mode=OperationMode.PREPARE_ONLY,
                resumes=tuple(to_selection_resume(doc) for doc in documents),
                user_answers=user_answers or {},
            )
        )
        await persist_application_plan(uow, record=record, plan=outcome.plan, ids=ids)
        await uow.commit()
        return PreparedApplication(record, outcome)
