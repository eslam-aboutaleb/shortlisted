"""Search settings endpoints (sub-plan 2.5.3, spec §56).

`GET /api/settings` reads the candidate's search preferences;
`PATCH` — and `PUT`, for the day-one scaffold — replaces them.
Both writes carry the version they were based on: a stale
version is a 409, so a concurrent edit is never silently lost.

The one error handled here is that version conflict, mapped
to 409 with the expected and actual versions in the body.
Everything else propagates: the exception handlers in
`middleware/errors.py` translate domain errors into
`application/problem+json` bodies carrying a trace id, so no
stack trace can reach a client.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse

from app.application.settings.use_cases import (
    SettingsResult,
    get_settings,
    update_settings,
)
from app.domain.common.errors import PermanentError
from app.domain.job_search.preferences import SearchPreferences
from app.domain.ports import Principal, UnitOfWork
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.middleware.errors import PROBLEM_TYPE, problem, trace_id_of
from app.interfaces.api.routers.deps import Depends_principal
from app.interfaces.api.schemas.settings import SettingsPayload, SettingsResponse

router = APIRouter(tags=["settings"])


async def get_uow() -> AsyncIterator[UnitOfWork]:
    """FastAPI dependency: one transaction per request."""
    async with SqlAlchemyUnitOfWork() as uow:
        yield uow


#: The UoW dependency, hoisted to a module-level singleton: a
#: `Depends(...)` call in an argument default would trip B008.
_uow_dependency = Depends(get_uow)


@router.get(
    "/settings",
    response_model=SettingsResponse,
    summary="The candidate's search preferences",
)
async def read_settings(
    principal: Principal = Depends_principal,
    uow: UnitOfWork = _uow_dependency,
) -> SettingsResponse:
    result = await get_settings(uow=uow, candidate_id=principal.candidate_id)
    return _response(result)


@router.patch(
    "/settings",
    response_model=SettingsResponse,
    summary="Replace the search preferences",
)
@router.put(
    "/settings",
    response_model=SettingsResponse,
    summary="Replace the search preferences",
)
async def replace_settings(
    payload: SettingsPayload,
    request: Request,
    principal: Principal = Depends_principal,
    uow: UnitOfWork = _uow_dependency,
) -> SettingsResponse | JSONResponse:
    """Replace the preferences; `payload.version` is the expected version."""
    preferences = SearchPreferences.from_dict(payload.model_dump())
    try:
        result = await update_settings(
            uow=uow,
            candidate_id=principal.candidate_id,
            preferences=preferences,
            expected_version=payload.version,
        )
    except PermanentError as exc:
        # The use case's only failure mode is a version
        # conflict: the stored preferences moved on since the
        # client read them. The client must re-read and retry,
        # so the conflict is a 409, not the generic 422 a
        # `PermanentError` maps to.
        return _conflict(request, exc)
    return _response(result)


def _response(result: SettingsResult) -> SettingsResponse:
    return SettingsResponse(version=result.version, **result.preferences.to_dict())


def _conflict(request: Request, exc: PermanentError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content=problem(
            status_code=status.HTTP_409_CONFLICT,
            title="Conflict",
            detail=exc.message,
            code="version_conflict",
            trace_id=trace_id_of(request),
            extra=exc.details,
        ),
        media_type=PROBLEM_TYPE,
    )


__all__ = ["get_uow", "router"]
