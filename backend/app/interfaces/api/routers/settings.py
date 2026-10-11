"""Search settings endpoints (spec §56).

`GET /api/settings` reads the candidate's search preferences;
`PATCH` — and `PUT`, for the day-one scaffold — replaces them.
Both writes carry the version they were based on: a stale
version is a 409, so a concurrent edit is never silently lost.

`GET /api/settings/system` and `PATCH /api/settings/system` are
the instant kill switch. The read re-stats the filesystem on every
call, the same read the worker and the submit path perform before
they act, so what this page shows and what the next attempt will
answer cannot drift apart; the write creates or removes the toggle's
state file, which is the toggle's persistence. There is deliberately
no cached stop decision anywhere in between.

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
from pydantic import BaseModel

from app.application.settings.use_cases import (
    SettingsResult,
    get_settings,
    update_settings,
)
from app.application.system.stop_policy import StopPolicy, StopState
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


# --- the instant kill switch -------------------------------------------------
#
# The payload and response shapes live here rather than in
# `interfaces/api/schemas/settings.py` because they describe no part of
# the candidate's search preferences: they are the two paths the stop
# policy stats, and the live answer it gave. `analytics.py` keeps its
# own response models for the same reason.


class SystemStopPayload(BaseModel):
    """The one thing the toggle is asked to do."""

    stopped: bool


class SystemStopResponse(BaseModel):
    """The live stop state, read from the filesystem on every request.

    `stopped` and `trigger` come from the same read the worker and the
    submit path make before they act, so the page can say exactly what
    the next attempt will be told. A stopped system stopped by the
    operator's file is stopped by a file this page cannot write, which
    is what `trigger` reveals.
    """

    stopped: bool
    trigger: str | None = None
    stop_file: str = ""
    stop_state_file: str = ""


@router.get(
    "/settings/system",
    response_model=SystemStopResponse,
    summary="The live stop state",
)
async def read_system_stop(
    request: Request,
    principal: Principal = Depends_principal,
) -> SystemStopResponse:
    """Whether applications are stopped, read fresh from the filesystem."""
    policy = _stop_policy(request)
    return _stop_response(policy, policy.is_stopped(principal.candidate_id))


@router.patch(
    "/settings/system",
    response_model=SystemStopResponse,
    summary="Create or clear the stop toggle",
)
async def replace_system_stop(
    payload: SystemStopPayload,
    request: Request,
    principal: Principal = Depends_principal,
) -> SystemStopResponse:
    """Stop or unstop the system from the settings page.

    The toggle writes the state file the policy stats, so the write and
    the check are the same mechanism: there is no cached decision for a
    restart to disagree with, and no second source of truth. An
    operator's STOP file is not the page's to remove - turning the
    toggle off cannot clear it, and the response still says so.
    """
    policy = _stop_policy(request)
    policy.set_persisted(payload.stopped)
    return _stop_response(policy, policy.is_stopped(principal.candidate_id))


def _stop_policy(request: Request) -> StopPolicy:
    """The stop policy as the deployment configured it."""
    return StopPolicy.from_settings(request.app.state.settings)


def _stop_response(policy: StopPolicy, state: StopState | None) -> SystemStopResponse:
    return SystemStopResponse(
        stopped=state is not None,
        trigger=(state.trigger if state is not None else None),
        stop_file=policy.stop_file,
        stop_state_file=policy.stop_state_file,
    )


__all__ = ["SystemStopPayload", "SystemStopResponse", "get_uow", "router"]
