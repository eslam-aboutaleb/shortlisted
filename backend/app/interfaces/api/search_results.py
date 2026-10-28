"""API composition for shared search-result inspection."""

from typing import Any

from fastapi import Request

from app.application.job.search_results import inspect_search_results as inspect_records
from app.domain.common.ids import CandidateId
from app.domain.job.job import Job
from app.domain.job_search.preferences import SearchPreferences
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.routers.discovery import get_fx_provider, get_sources


async def inspect_search_results(
    candidates: tuple[Job, ...],
    *,
    preferences: SearchPreferences,
    country: str | None,
    candidate_id: CandidateId,
    request: Request,
    uow: SqlAlchemyUnitOfWork,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    from app.interfaces.api.routers.jobs import get_uow

    factory = getattr(
        request.state, "capability_uow_factory", None
    ) or request.app.dependency_overrides.get(get_uow, get_uow)
    return await inspect_records(
        candidates,
        preferences=preferences,
        country=country,
        candidate_id=candidate_id,
        sources=get_sources(request),
        fx=get_fx_provider(request),
        uow_factory=factory,
        uow=uow,
    )
