"""Read and write endpoints for the candidate profile and its career facts.

The onboarding wizard's extraction review reads these after a CV
has been uploaded and extracted, and writes back the candidate's
own corrections to what the parser got wrong. Reads and writes go
through the same UnitOfWork every other endpoint uses.

**Every read and write is candidate-scoped by construction.** The
principal supplies the `candidate_id`; it is never a parameter, so
nothing in a request body can widen it, and it sits in the `WHERE`
clause rather than being checked afterwards. A fact belonging to
another candidate is the same 404 as an id that was never issued -
a 403 would confirm the id exists, which is itself the leak (the
note on scoping in `routers/history.py`).

The write surface is deliberately narrower than what is stored: a
profile edit carries the contact and identity fields, a fact edit
carries what the fact says, and neither can touch `evidence`,
`origin` or `confidence`. A candidate correcting their employer's
spelling must not be able to re-point the passage a claim is
grounded in, because the evidence store is what makes an answer
engine's output trustworthy.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import JSONResponse

from app.application.candidate.create_fact import ManualFact, create_manual_fact
from app.application.candidate.update_profile import (
    FactEdits,
    ProfileEdits,
    delete_fact,
    update_fact,
    update_profile,
)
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
    FactEditPayload,
    ManualFactPayload,
    ProfileEditPayload,
)


def get_uow() -> UnitOfWork:
    """Production UoW: one transaction per read."""
    return SqlAlchemyUnitOfWork()


Depends_uow = Depends(get_uow)

#: One detail string for "there is no profile", shared by the read and the
#: write: a 404 that named a different reason would let a caller tell an
#: unextracted candidate from a deleted one.
_NO_PROFILE = "no profile yet; upload a CV first"

router = APIRouter(tags=["profile"])


def _no_fact(fact_id: str) -> str:
    """The detail for a fact that is not this candidate's.

    One wording for "no such id" and "not your id": the two are
    indistinguishable from outside, which is what keeps a 404 from
    confirming that an id was ever issued.
    """
    return f"no fact {fact_id!r} for this candidate"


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
        return _not_found(request, "profile", _NO_PROFILE)
    return _profile_response(profile)


@router.get(
    "/profile/facts",
    response_model=list[CareerFactResponse],
    summary="The candidate's career facts and review permissions",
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
        return _not_found(request, "career_fact", _no_fact(fact_id))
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


@router.put(
    "/profile",
    response_model=CandidateProfileResponse,
    summary="Replace the candidate's editable profile fields",
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "No profile extracted yet"},
    },
)
async def put_profile(
    payload: ProfileEditPayload,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: UnitOfWork = Depends_uow,
) -> Any:
    """The candidate's own corrections to the extracted profile.

    A replacement, not a merge: the fields in the body become the stored
    profile, so an empty optional field means the candidate does not have
    one of these. `original_resume_id` and `extracted_at` are not in the
    body and not affected - a correction cannot re-point a profile at a
    resume it did not come from.
    """
    edits = ProfileEdits(
        full_name=payload.full_name,
        email=payload.email,
        phone=payload.phone,
        location_city=payload.location_city,
        location_country=payload.location_country,
        headline=payload.headline,
        summary=payload.summary,
        links=tuple(payload.links),
    )
    async with uow:
        updated = await update_profile(
            uow=uow,
            candidate_id=principal.candidate_id,
            edits=edits,
        )
    if updated is None:
        return _not_found(request, "profile", _NO_PROFILE)
    return _profile_response(updated)


@router.post(
    "/profile/facts",
    response_model=CareerFactResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Record a candidate-authored fact for review",
)
async def create_fact(
    payload: ManualFactPayload, *, principal: Any = Depends_principal, uow: UnitOfWork = Depends_uow
) -> CareerFactResponse:
    async with uow:
        fact = await create_manual_fact(
            uow=uow,
            candidate_id=principal.candidate_id,
            fact_id=FactId(str(uuid4())),
            authored=ManualFact(**payload.model_dump()),
        )
    return _fact_response(fact)


@router.patch(
    "/profile/facts/{fact_id}",
    response_model=CareerFactResponse,
    summary="Correct one career fact",
    responses={status.HTTP_404_NOT_FOUND: {"description": "No such fact"}},
)
async def patch_fact(
    fact_id: str,
    payload: FactEditPayload,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: UnitOfWork = Depends_uow,
) -> Any:
    """Apply the candidate's corrections to one of their own facts.

    Only the fields the request carries change, so a field is cleared by
    sending it empty and left alone by omitting it. 404 for an id that is
    not the principal's, identical to one that was never issued.
    """
    async with uow:
        updated = await update_fact(
            uow=uow,
            candidate_id=principal.candidate_id,
            fact_id=FactId(fact_id),
            edits=_fact_edits(payload),
        )
    if updated is None:
        return _not_found(request, "career_fact", _no_fact(fact_id))
    return _fact_response(updated)


@router.delete(
    "/profile/facts/{fact_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
    summary="Delete one career fact",
    responses={status.HTTP_404_NOT_FOUND: {"description": "No such fact"}},
)
async def remove_fact(
    fact_id: str,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: UnitOfWork = Depends_uow,
) -> Any:
    """Delete one of the candidate's own facts, and nothing else.

    A deliberate act: a deleted fact stops grounding answers, which is
    the point of asking for it. 404 for an id that is not the principal's,
    so a guessable id can neither confirm a fact exists nor remove
    somebody else's.
    """
    async with uow:
        deleted = await delete_fact(
            uow=uow,
            candidate_id=principal.candidate_id,
            fact_id=FactId(fact_id),
        )
    if not deleted:
        return _not_found(request, "career_fact", _no_fact(fact_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _fact_edits(payload: FactEditPayload) -> FactEdits:
    """The fields the request actually carried, and only those.

    `model_fields_set` is what makes this a PATCH: an omitted field keeps
    its stored value, and a field sent empty clears it.
    """
    carried = payload.model_fields_set
    return FactEdits(
        title=payload.title if "title" in carried else None,
        organization=payload.organization if "organization" in carried else None,
        description=payload.description if "description" in carried else None,
        started_on=payload.started_on if "started_on" in carried else None,
        ended_on=payload.ended_on if "ended_on" in carried else None,
        months_duration=payload.months_duration if "months_duration" in carried else None,
        allowed_for_application=(
            payload.allowed_for_application if "allowed_for_application" in carried else None
        ),
        is_current=payload.is_current if "is_current" in carried else None,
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


__all__ = [
    "get_fact",
    "get_profile",
    "get_uow",
    "list_facts",
    "patch_fact",
    "put_profile",
    "remove_fact",
    "router",
]
