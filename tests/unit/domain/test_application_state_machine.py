"""The application state machine and its transition table."""

from __future__ import annotations

import pytest

from app.domain.application.state_machine import (
    TERMINAL_STATES,
    TRANSITIONS,
    ApplicationEvent,
    OperationMode,
    allowed_events,
    assert_mode_allows_submission,
    can_transition,
    is_terminal,
    next_status,
)
from app.domain.common.errors import PermanentError
from app.domain.ports import ApplicationStatus

pytestmark = pytest.mark.unit


def test_every_state_is_reachable_from_discovered() -> None:
    """A state nothing can reach is dead code or a typo in the table."""
    seen = {ApplicationStatus.DISCOVERED}
    frontier = [ApplicationStatus.DISCOVERED]
    while frontier:
        for target in TRANSITIONS[frontier.pop()].values():
            if target not in seen:
                seen.add(target)
                frontier.append(target)
    assert set(ApplicationStatus) - seen == set()


def test_terminal_states_have_no_outgoing_events_except_explicit_review() -> None:
    assert ApplicationStatus.SUBMITTED in TERMINAL_STATES
    assert ApplicationStatus.REJECTED in TERMINAL_STATES
    assert ApplicationStatus.DUPLICATE in TERMINAL_STATES
    assert ApplicationStatus.EXPIRED in TERMINAL_STATES
    assert TRANSITIONS[ApplicationStatus.SUBMITTED] == {}
    assert ApplicationStatus.FAILED not in TERMINAL_STATES


def test_happy_path_reaches_submitted_only_via_confirmed_submit() -> None:
    path = [
        ApplicationEvent.START_PLANNING,
        ApplicationEvent.START_GATHERING,
        ApplicationEvent.START_GENERATING,
        ApplicationEvent.START_VALIDATING,
        ApplicationEvent.START_PREPARING,
        ApplicationEvent.READY_FOR_REVIEW,
        ApplicationEvent.USER_APPROVED,  # -> SUBMITTING
        ApplicationEvent.SUBMISSION_CONFIRMED,
    ]
    status = ApplicationStatus.DISCOVERED
    for event in path:
        status = next_status(status, event)
    assert status is ApplicationStatus.SUBMITTED


def test_unconfirmed_submit_lands_in_uncertain_not_submitted() -> None:
    """A click is not proof. Without a confirmation artefact, be honest."""
    status = next_status(
        ApplicationStatus.SUBMITTING, ApplicationEvent.SUBMISSION_UNVERIFIED
    )
    assert status is ApplicationStatus.SUBMISSION_UNCERTAIN
    assert status is not ApplicationStatus.SUBMITTED


def test_submitted_cannot_be_retried() -> None:
    """No path out of SUBMITTED: this is the double-submit guard's floor."""
    assert not can_transition(ApplicationStatus.SUBMITTED, ApplicationEvent.RETRY)
    with pytest.raises(PermanentError) as exc:
        next_status(ApplicationStatus.SUBMITTED, ApplicationEvent.RETRY)
    assert exc.value.details["is_terminal"] is True


def test_cannot_skip_review_to_submit() -> None:
    with pytest.raises(PermanentError):
        next_status(ApplicationStatus.PLANNING, ApplicationEvent.USER_APPROVED)


def test_cannot_submit_from_generating() -> None:
    with pytest.raises(PermanentError):
        next_status(
            ApplicationStatus.GENERATING_ANSWERS, ApplicationEvent.START_SUBMITTING
        )


def test_illegal_transition_reports_allowed_events() -> None:
    with pytest.raises(PermanentError) as exc:
        next_status(ApplicationStatus.VALIDATING, ApplicationEvent.SUBMISSION_CONFIRMED)
    assert "start_preparing" in exc.value.details["allowed_events"]


def test_blocked_and_skipped_are_retryable() -> None:
    assert next_status(ApplicationStatus.BLOCKED, ApplicationEvent.RETRY) is (
        ApplicationStatus.DISCOVERED
    )
    assert next_status(ApplicationStatus.SKIPPED, ApplicationEvent.RETRY) is (
        ApplicationStatus.DISCOVERED
    )


def test_crashed_submit_returns_to_review_not_to_the_top() -> None:
    """A failed submit resumes from review, so the user still approves."""
    assert next_status(ApplicationStatus.SUBMITTING, ApplicationEvent.RETRY) is (
        ApplicationStatus.READY_FOR_REVIEW
    )


def test_user_declined_is_reachable_and_retryable() -> None:
    status = next_status(
        ApplicationStatus.READY_FOR_REVIEW, ApplicationEvent.USER_DECLINED
    )
    assert status is ApplicationStatus.USER_DECLINED
    assert next_status(status, ApplicationEvent.RETRY) is ApplicationStatus.DISCOVERED


def test_allowed_events_matches_table() -> None:
    assert set(allowed_events(ApplicationStatus.SUBMITTED)) == set()
    assert ApplicationEvent.FAIL in allowed_events(ApplicationStatus.PLANNING)


def test_is_terminal_agrees_with_table() -> None:
    for status, events in TRANSITIONS.items():
        assert is_terminal(status) == (not events)


def test_prepare_only_can_never_submit() -> None:
    with pytest.raises(PermanentError) as exc:
        assert_mode_allows_submission(OperationMode.PREPARE_ONLY)
    assert "PREPARE_ONLY" in str(exc.value)


def test_review_and_submit_mode_is_permitted() -> None:
    assert assert_mode_allows_submission(OperationMode.REVIEW_AND_SUBMIT) is None
