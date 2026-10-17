"""Unit tests for browser control lease domain model."""

from __future__ import annotations

import pytest

from app.domain.browser.lease import ControlLease, InterventionType, LeaseState

pytestmark = pytest.mark.unit


def test_control_lease_lifecycle() -> None:
    lease = ControlLease(
        session_id="sess_123",
        application_id="app_456",
    )
    assert lease.state == LeaseState.AGENT_EXCLUSIVE
    assert lease.intervention_type == InterventionType.NONE

    # Require intervention
    lease.require_intervention(
        InterventionType.MFA,
        reason="Two-factor authentication code sent via SMS",
        current_url="https://auth.company.com/mfa",
    )
    assert lease.state == LeaseState.INTERVENTION_REQUIRED
    assert lease.intervention_type == InterventionType.MFA
    assert lease.intervention_reason == "Two-factor authentication code sent via SMS"
    assert lease.last_checkpoint_url == "https://auth.company.com/mfa"
    assert lease.checkpoint_verification_status == "PENDING"

    # User takeover
    lease.takeover(user_id="user_admin")
    assert lease.state == LeaseState.USER_TAKEOVER
    assert lease.taken_over_by == "user_admin"

    # Release back to agent
    lease.release_to_agent(verified=True)
    assert lease.state == LeaseState.AGENT_EXCLUSIVE
    assert lease.taken_over_by is None
    assert lease.checkpoint_verification_status == "VERIFIED"

    # End session
    lease.release()
    assert lease.state == LeaseState.RELEASED
