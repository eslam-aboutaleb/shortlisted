"""Unit tests for AutomationPolicy value object and rules."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.domain.automation.policy import (
    AutoApplyMode,
    AutomationPolicy,
)
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId


def test_automation_policy_defaults() -> None:
    policy = AutomationPolicy(candidate_id=CandidateId("test-candidate"))
    assert policy.mode == AutoApplyMode.REVIEW_EACH
    assert policy.is_active is True
    assert policy.allows_auto_submit is False
    assert policy.is_recurring_submit is False
    assert policy.policy_version == 1
    assert policy.min_fit_score == 60


def test_recurring_submit_forbidden_without_auto_apply_mode() -> None:
    with pytest.raises(
        PermanentError, match="is_recurring_submit requires AUTO_APPLY_ELIGIBLE"
    ):
        AutomationPolicy(
            candidate_id=CandidateId("test-candidate"),
            mode=AutoApplyMode.REVIEW_EACH,
            is_recurring_submit=True,
        )


def test_approval_alone_cannot_enable_missing_unattended_executor() -> None:
    now = datetime.now(UTC)
    policy = AutomationPolicy(
        candidate_id=CandidateId("test-candidate"),
        mode=AutoApplyMode.AUTO_APPLY_ELIGIBLE,
        is_recurring_submit=True,
        confirmed_at=now,
    )
    assert policy.is_active is True
    assert policy.allows_auto_submit is False


def test_revoked_policy_is_inactive_and_disallows_auto_submit() -> None:
    now = datetime.now(UTC)
    policy = AutomationPolicy(
        candidate_id=CandidateId("test-candidate"),
        mode=AutoApplyMode.AUTO_APPLY_ELIGIBLE,
        is_recurring_submit=True,
        confirmed_at=now,
        revoked_at=now,
    )
    assert policy.is_active is False
    assert policy.allows_auto_submit is False


def test_invalid_min_fit_score() -> None:
    with pytest.raises(PermanentError, match="min_fit_score must be between 0 and 100"):
        AutomationPolicy(
            candidate_id=CandidateId("test-candidate"),
            min_fit_score=105,
        )


def test_invalid_max_apps() -> None:
    with pytest.raises(PermanentError, match="max_apps_per_run must be at least 1"):
        AutomationPolicy(
            candidate_id=CandidateId("test-candidate"),
            max_apps_per_run=0,
        )
