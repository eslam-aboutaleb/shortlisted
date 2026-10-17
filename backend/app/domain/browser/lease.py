"""Control lease domain model for browser sessions.

Provides explicit lease state tracking between autonomous agent execution
and user takeover (e.g. for MFA, CAPTCHA, or custom manual input).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any


class LeaseState(StrEnum):
    AGENT_EXCLUSIVE = "AGENT_EXCLUSIVE"
    USER_TAKEOVER = "USER_TAKEOVER"
    INTERVENTION_REQUIRED = "INTERVENTION_REQUIRED"
    RELEASED = "RELEASED"


class InterventionType(StrEnum):
    NONE = "NONE"
    MFA = "MFA"
    CAPTCHA = "CAPTCHA"
    LOGIN = "LOGIN"
    CUSTOM_FIELD = "CUSTOM_FIELD"
    UNSUPPORTED_UPLOAD = "UNSUPPORTED_UPLOAD"
    PAYMENT_GATEWAY = "PAYMENT_GATEWAY"


@dataclass
class ControlLease:
    session_id: str
    application_id: str
    state: LeaseState = LeaseState.AGENT_EXCLUSIVE
    intervention_type: InterventionType = InterventionType.NONE
    intervention_reason: str | None = None
    taken_over_by: str | None = None  # user ID or username
    acquired_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    last_checkpoint_url: str | None = None
    last_checkpoint_at: datetime | None = None
    checkpoint_verification_status: str = "PENDING"  # PENDING, VERIFIED, FAILED
    metadata: dict[str, Any] = field(default_factory=dict)

    def require_intervention(
        self,
        intervention_type: InterventionType,
        reason: str,
        current_url: str | None = None,
    ) -> None:
        """Mark that autonomous agent has paused and requires human intervention."""
        self.state = LeaseState.INTERVENTION_REQUIRED
        self.intervention_type = intervention_type
        self.intervention_reason = reason
        if current_url:
            self.last_checkpoint_url = current_url
        self.last_checkpoint_at = datetime.now(UTC)
        self.checkpoint_verification_status = "PENDING"

    def takeover(self, user_id: str) -> None:
        """User explicitly takes over browser control."""
        self.state = LeaseState.USER_TAKEOVER
        self.taken_over_by = user_id

    def release_to_agent(self, verified: bool = True) -> None:
        """User finishes intervention or manual control and hands lease back to agent."""
        self.state = LeaseState.AGENT_EXCLUSIVE
        self.intervention_type = InterventionType.NONE
        self.intervention_reason = None
        self.taken_over_by = None
        self.checkpoint_verification_status = "VERIFIED" if verified else "FAILED"
        self.last_checkpoint_at = datetime.now(UTC)

    def release(self) -> None:
        """End of session or teardown."""
        self.state = LeaseState.RELEASED
