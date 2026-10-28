"""Read owned, current policy immediately before preparation/submission."""

from collections.abc import Awaitable, Callable

from fastapi import Request

from app.application.application.policy import enforce_listing_availability
from app.application.application.policy import enforce_saved_exclusions as enforce_saved_exclusions
from app.application.application.submit import SubmissionRequest
from app.domain.common.errors import NeedsUserActionError
from app.domain.common.ids import CandidateId
from app.domain.common.text_norm import stable_hash
from app.infrastructure.db.mappers.job import record_to_job
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.listing_evidence import refresh_owned_listing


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
