"""Control leases bound to owned live browser runs and signed resume tokens."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request

from app.domain.browser.lease import LeaseState
from app.domain.common.ids import ApplicationId
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.routers.deps import Depends_principal
from app.interfaces.api.schemas.browser_lease import (
    ControlLeaseResponse,
    HandbackRequest,
    TakeoverRequest,
)

router = APIRouter(prefix="/applications", tags=["browser-lease"])


def get_uow() -> SqlAlchemyUnitOfWork:
    return SqlAlchemyUnitOfWork()


Depends_uow = Depends(get_uow)


async def _entry(
    application_id: str, principal: Any, request: Request, uow: SqlAlchemyUnitOfWork
) -> Any:
    from app.interfaces.api.routers import applications

    async with uow:
        record = await applications._record(uow, principal.candidate_id, application_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Application not found")
    entry = applications.get_run_registry(request).get(ApplicationId(application_id))
    if entry is None:
        raise HTTPException(
            status_code=409,
            detail="No live browser on this worker; open or recover the application first",
        )
    return entry


def _response(application_id: str, entry: Any) -> ControlLeaseResponse:
    checkpoint = entry.run.checkpoint
    return ControlLeaseResponse(
        session_id=str(checkpoint.session_id),
        application_id=application_id,
        state=LeaseState.USER_TAKEOVER if entry.control_owner else LeaseState.AGENT_EXCLUSIVE,
        taken_over_by=entry.control_owner,
        acquired_at=entry.control_metadata.get("acquired_at", datetime.now(UTC)),
        last_checkpoint_url=checkpoint.url,
        last_checkpoint_at=entry.control_metadata.get("checked_at"),
        checkpoint_verification_status=entry.control_metadata.get("verification", "PENDING"),
        metadata={},
    )


@router.get("/{application_id}/browser/lease", response_model=ControlLeaseResponse)
async def get_browser_lease(
    application_id: str,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> ControlLeaseResponse:
    return _response(application_id, await _entry(application_id, principal, request, uow))


@router.post("/{application_id}/browser/lease/takeover", response_model=ControlLeaseResponse)
async def takeover_browser_lease(
    application_id: str,
    body: TakeoverRequest,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> ControlLeaseResponse:
    from app.interfaces.api.routers import applications

    _ = body
    entry = await _entry(application_id, principal, request, uow)
    registry = applications.get_run_registry(request)
    async with registry.submit_guard(ApplicationId(application_id)):
        if entry.control_owner:
            if entry.control_owner != str(principal.candidate_id):
                raise HTTPException(
                    status_code=409, detail="Browser is controlled by another owner"
                )
            return _response(application_id, entry)
        pause = await applications.pause_application(
            application_id,
            request=request,
            principal=principal,
            uow=uow,
            ids=applications.get_ids(),
            signer=applications.get_signer(request),
            clock=applications.get_clock(),
            registry=registry,
        )
        if not isinstance(pause, applications.PausePayload):
            raise HTTPException(status_code=409, detail="Browser could not be paused")
        entry.control_owner = str(principal.candidate_id)
        entry.control_metadata = {
            "resume_token": pause.resume_token,
            "acquired_at": datetime.now(UTC),
        }
        return _response(application_id, entry)


@router.post("/{application_id}/browser/lease/handback", response_model=ControlLeaseResponse)
async def handback_browser_lease(
    application_id: str,
    body: HandbackRequest,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> ControlLeaseResponse:
    from app.interfaces.api.routers import applications

    entry = await _entry(application_id, principal, request, uow)
    registry = applications.get_run_registry(request)
    async with registry.submit_guard(ApplicationId(application_id)):
        if entry.control_owner != str(principal.candidate_id):
            raise HTTPException(
                status_code=409, detail="Take over this browser before handing it back"
            )
        token = entry.control_metadata.get("resume_token")
        if not token or not body.verified:
            raise HTTPException(
                status_code=409, detail="A signed pause and explicit handback are required"
            )
        # Observe the actual browser before allowing the token-validated resume.
        page = entry.run.driver.page
        checkpoint = entry.run.checkpoint
        if urlsplit(str(page.url)).netloc != urlsplit(checkpoint.url).netloc:
            raise HTTPException(
                status_code=409, detail="The employer origin changed during takeover"
            )
        if not await entry.run.adapter.detect_application(page):
            raise HTTPException(status_code=409, detail="The employer form could not be verified")
        # Re-extract the form rather than treating a responsive tab as a verified
        # checkpoint. Resume still checks challenges and the signed pause token.
        await entry.run.adapter.extract_form(page, step_index=checkpoint.step_index)
        entry.control_owner = None
        try:
            await applications.resume_application(
                application_id,
                applications.ResumeRequest(token=token),
                request=request,
                principal=principal,
                uow=uow,
                ids=applications.get_ids(),
                registry=registry,
                spent=applications.get_spent_tokens(request),
            )
        except BaseException:
            entry.control_owner = str(principal.candidate_id)
            raise
        entry.control_metadata = {"checked_at": datetime.now(UTC), "verification": "VERIFIED"}
        return _response(application_id, entry)
