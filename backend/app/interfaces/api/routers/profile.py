"""Read endpoints for the candidate profile and its career facts.

The onboarding wizard's extraction review reads these after a CV
has been uploaded and extracted. Writes happen in the extraction
use case; these are read-only views over the same UnitOfWork
every other endpoint uses.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse

from app.domain.candidate.career import CandidateProfile, CareerFact, EvidenceSpan
from app.domain.common.ids import FactId
from app.domain.ports import UnitOfWork
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.middleware.errors import PROBLEM_TYPE, problem, trace_id_of
from app.interfaces.api.routers.deps import Depends_principal
from app.interfaces.api.schemas.profile import (
    CandidateProfileResponse,
    CareerFactResponse,
    EvidenceSpanResponse,
)


def get_uow() -> UnitOfWork:
    """Production UoW: one transaction per read."""
    return SqlAlchemyUnitOfWork()


Depends_uow = Depends(get_uow)

router = APIRouter(tags=["profile"])


@router.get(
    "/profile",
    response_model=CandidateProfileResponse,
    summary="The candidate profile",
    responses={status.HTTP_404_NOT_FOUND: {"description": "No profile extracted yet"}},
)
async def get_profile(
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: UnitOfWork = Depends_uow,
) -> Any:
    """The profile extracted from the candidate's CV."""
    async with uow:
        profile = await uow.repositories.candidate_profiles.get(principal.candidate_id)
    if profile is None:
        return _not_found(request, "profile", "no profile yet; upload a CV first")
    return _profile_response(profile)


@router.get(
    "/profile/facts",
    response_model=list[CareerFactResponse],
    summary="The candidate's verified career facts",
)
async def list_facts(
    *,
    principal: Any = Depends_principal,
    uow: UnitOfWork = Depends_uow,
) -> Any:
    """Every career fact, newest first, with its evidence."""
    async with uow:
        facts = await uow.repositories.career_facts.list_for_candidate(
            candidate_id=principal.candidate_id
        )
    return [_fact_response(fact) for fact in facts]


@router.get(
    "/profile/facts/{fact_id}",
    response_model=CareerFactResponse,
    summary="One career fact",
    responses={status.HTTP_404_NOT_FOUND: {"description": "No such fact"}},
)
async def get_fact(
    *,
    request: Request,
    fact_id: str,
    principal: Any = Depends_principal,
    uow: UnitOfWork = Depends_uow,
) -> Any:
    """A single career fact by id, scoped to the candidate."""
    async with uow:
        fact = await uow.repositories.career_facts.get(
            FactId(fact_id), candidate_id=principal.candidate_id
        )
    if fact is None:
        return _not_found(request, "career_fact", f"no fact {fact_id!r} for this candidate")
    return _fact_response(fact)


def _not_found(request: Request, code: str, detail: str) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content=problem(
            status_code=status.HTTP_404_NOT_FOUND,
            title="Not found",
            detail=detail,
            code=code,
            trace_id=trace_id_of(request),
        ),
        media_type=PROBLEM_TYPE,
    )


def _profile_response(profile: CandidateProfile) -> CandidateProfileResponse:
    return CandidateProfileResponse(
        full_name=profile.full_name,
        email=profile.email,
        phone=profile.phone,
        location_city=profile.location_city,
        location_country=profile.location_country,
        headline=profile.headline,
        summary=profile.summary,
        links=list(profile.links),
        original_resume_id=(
            str(profile.original_resume_id) if profile.original_resume_id else None
        ),
        extracted_at=profile.extracted_at,
    )


def _fact_response(fact: CareerFact) -> CareerFactResponse:
    return CareerFactResponse(
        id=str(fact.id),
        category=fact.category,
        title=fact.title,
        organization=fact.organization,
        description=fact.description,
        started_on=fact.started_on,
        ended_on=fact.ended_on,
        months_duration=fact.months_duration,
        origin=fact.origin,
        confidence=fact.confidence,
        allowed_for_application=fact.allowed_for_application,
        is_current=fact.is_current,
        evidence=[_span_response(span) for span in fact.evidence],
    )


def _span_response(span: EvidenceSpan) -> EvidenceSpanResponse:
    return EvidenceSpanResponse(
        source_id=span.source_id,
        source_kind=span.source_kind,
        start=span.start,
        end=span.end,
        excerpt=span.excerpt,
        section=span.section,
    )


__all__ = ["get_uow", "router"]
