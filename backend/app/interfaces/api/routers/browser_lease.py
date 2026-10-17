"""Browser Control Lease API router (Plan 43 / Issue #2)."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends

from app.domain.browser.lease import ControlLease, LeaseState
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.routers.deps import Depends_principal
from app.interfaces.api.schemas.browser_lease import (
    ControlLeaseResponse,
    HandbackRequest,
    TakeoverRequest,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/applications", tags=["browser-lease"])

# In-memory lease registry keyed by application_id
_ACTIVE_LEASES: dict[str, ControlLease] = {}


def get_uow() -> SqlAlchemyUnitOfWork:
    return SqlAlchemyUnitOfWork()


Depends_uow = Depends(get_uow)


def _get_or_create_lease(application_id: str) -> ControlLease:
    if application_id not in _ACTIVE_LEASES:
        _ACTIVE_LEASES[application_id] = ControlLease(
            session_id=str(uuid.uuid4()),
            application_id=application_id,
            state=LeaseState.AGENT_EXCLUSIVE,
            acquired_at=datetime.now(UTC),
        )
    return _ACTIVE_LEASES[application_id]


def _to_lease_response(lease: ControlLease) -> ControlLeaseResponse:
    return ControlLeaseResponse(
        session_id=lease.session_id,
        application_id=lease.application_id,
        state=lease.state,
        intervention_type=lease.intervention_type,
        intervention_reason=lease.intervention_reason,
        taken_over_by=lease.taken_over_by,
        acquired_at=lease.acquired_at,
        last_checkpoint_url=lease.last_checkpoint_url,
        last_checkpoint_at=lease.last_checkpoint_at,
        checkpoint_verification_status=lease.checkpoint_verification_status,
        metadata=lease.metadata,
    )


@router.get("/{application_id}/browser/lease", response_model=ControlLeaseResponse)
async def get_browser_lease(
    application_id: str,
    principal: Any = Depends_principal,  # noqa: ARG001
    uow: SqlAlchemyUnitOfWork = Depends_uow,  # noqa: ARG001
) -> ControlLeaseResponse:
    """Get the current control lease status for the given application's browser session."""
    lease = _get_or_create_lease(application_id)
    return _to_lease_response(lease)


@router.post("/{application_id}/browser/lease/takeover", response_model=ControlLeaseResponse)
async def takeover_browser_lease(
    application_id: str,
    body: TakeoverRequest,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,  # noqa: ARG001
) -> ControlLeaseResponse:
    """User takes over manual browser control from autonomous agent."""
    lease = _get_or_create_lease(application_id)
    user_id = body.user_id or str(getattr(principal, "candidate_id", "candidate"))
    lease.takeover(user_id)
    if body.reason:
        lease.metadata["takeover_reason"] = body.reason
    return _to_lease_response(lease)


@router.post("/{application_id}/browser/lease/handback", response_model=ControlLeaseResponse)
async def handback_browser_lease(
    application_id: str,
    body: HandbackRequest,
    principal: Any = Depends_principal,  # noqa: ARG001
    uow: SqlAlchemyUnitOfWork = Depends_uow,  # noqa: ARG001
) -> ControlLeaseResponse:
    """User hands control lease back to the agent with checkpoint verification."""
    lease = _get_or_create_lease(application_id)
    lease.release_to_agent(verified=body.verified)
    if body.notes:
        lease.metadata["handback_notes"] = body.notes
    return _to_lease_response(lease)
