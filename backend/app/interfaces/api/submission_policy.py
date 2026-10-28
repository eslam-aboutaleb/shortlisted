"""Read owned, current policy immediately before preparation/submission."""

from collections.abc import Awaitable, Callable

from fastapi import Request

from app.application.application.policy import enforce_exclusions, enforce_listing_availability
from app.application.application.submit import SubmissionRequest
from app.application.job.eligibility import listing_remote_evidence
from app.application.settings.use_cases import get_settings
from app.domain.common.clock import SystemClock
from app.domain.common.errors import NeedsUserActionError
from app.domain.common.ids import CandidateId
from app.domain.common.text_norm import stable_hash
from app.domain.job.job import Job
from app.infrastructure.db.mappers.job import job_to_record, record_to_job
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.listing_evidence import refresh_owned_listing


async def enforce_saved_exclusions(
    job: Job,
    *,
    candidate_id: CandidateId,
    uow: SqlAlchemyUnitOfWork,
) -> None:
    assert uow.repositories is not None
    saved = await get_settings(uow=uow, candidate_id=candidate_id)
    policy = await uow.repositories.automation_policies.get_active(candidate_id)
    enforce_exclusions(job, preferences=saved.preferences, policy=policy)
    if saved.preferences.eligibility_country:
        now = SystemClock().now()
        residence = listing_remote_evidence(
            job_to_record(job, candidate_id=candidate_id, discovered_at=now),
            country=saved.preferences.eligibility_country,
            now=now,
        )
        if not saved.preferences.eligibility_policy.accepts(residence):
            raise NeedsUserActionError(
                "Current residence policy blocks this listing; refresh and review its evidence",
                details={"remote_eligibility": residence.to_dict()},
            )


def submission_policy_check(
    *, request: Request, uow: SqlAlchemyUnitOfWork, candidate_id: CandidateId
) -> Callable[[SubmissionRequest], Awaitable[None]]:
    """One owned refresh per submission; fresh saved exclusions on every call."""
    from app.domain.connections.capability import ServiceType
    from app.interfaces.api.capabilities import connection_authorizer
    from app.interfaces.api.routers.applications import get_uow

    authorize_browser = connection_authorizer(request, candidate_id, ServiceType.BROWSER, get_uow)
    refreshed = False

    async def check(submission: SubmissionRequest) -> None:
        nonlocal refreshed
        await authorize_browser()
        assert uow.repositories is not None
        current = await uow.repositories.jobs.get(submission.job_id, candidate_id=candidate_id)
        if current is None:
            raise NeedsUserActionError("The owned listing is unavailable")
        await enforce_saved_exclusions(record_to_job(current), candidate_id=candidate_id, uow=uow)
        if not refreshed and getattr(request.app.state, "sources", None) is not None:
            country = (
                current.raw_source_data.get("agent_listing_evidence", {})
                .get("geographic_eligibility", {})
                .get("country")
            )
            current = await refresh_owned_listing(
                current, request=request, uow=uow, country=country
            )
            refreshed = True
        enforce_listing_availability(record_to_job(current))
        planned_hash = submission.outcome.plan.listing_content_hash
        if current.description_text != submission.job.description or (
            planned_hash is not None and planned_hash != stable_hash(current.description_text)
        ):
            raise NeedsUserActionError(
                "The listing changed since planning; review a fresh application plan"
            )
        await enforce_saved_exclusions(record_to_job(current), candidate_id=candidate_id, uow=uow)

    return check
