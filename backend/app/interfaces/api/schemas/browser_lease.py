"""Schemas for Browser Work & Control Lease (Plan 43 / Issue #2)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.domain.browser.lease import InterventionType, LeaseState


class ControlLeaseResponse(BaseModel):
    session_id: str
    application_id: str
    state: LeaseState
    intervention_type: InterventionType = InterventionType.NONE
    intervention_reason: str | None = None
    taken_over_by: str | None = None
    acquired_at: datetime
    last_checkpoint_url: str | None = None
    last_checkpoint_at: datetime | None = None
    checkpoint_verification_status: str = "PENDING"
    metadata: dict[str, Any] = Field(default_factory=dict)


class TakeoverRequest(BaseModel):
    user_id: str | None = "candidate"
    reason: str | None = None


class HandbackRequest(BaseModel):
    verified: bool = True
    notes: str | None = None
