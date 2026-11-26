"""The two edges out of `SUBMISSION_UNCERTAIN` (spec §29, §53, §54).

An unconfirmed submission used to be a dead end: the only edge out was
`REJECT`, no endpoint applied even that, and the candidate was stranded in a
status nothing could move. These tests pin the shape of the recovery:

* `SUBMISSION_CONFIRMED` - carrying the candidate's own confirmation
  artefact - lands in `SUBMITTED` and nowhere else, and only from the two
  statuses where a confirmation is meaningful;
* `RETRY` returns the application to `READY_FOR_REVIEW` for a *fresh review
  cycle* - never to `SUBMITTING`, and never applied by the system itself;
* `REJECT` remains for "it actually failed", and nothing else is legal.

The mode ladder (`PREPARE_ONLY` can never submit) is enforced at the
endpoints, and is pinned in `tests/integration/test_applications_api.py`.
"""

from __future__ import annotations

import pytest

from app.domain.application.state_machine import (
    TRANSITIONS,
    ApplicationEvent,
    can_transition,
    next_status,
)
from app.domain.common.errors import PermanentError
from app.domain.ports import ApplicationStatus

pytestmark = pytest.mark.unit


def test_an_uncertain_submission_has_two_user_carrying_edges_out() -> None:
    edges = TRANSITIONS[ApplicationStatus.SUBMISSION_UNCERTAIN]

    assert (
        next_status(
            ApplicationStatus.SUBMISSION_UNCERTAIN,
            ApplicationEvent.SUBMISSION_CONFIRMED,
        )
        is ApplicationStatus.SUBMITTED
    )
    assert (
        next_status(ApplicationStatus.SUBMISSION_UNCERTAIN, ApplicationEvent.RETRY)
        is ApplicationStatus.READY_FOR_REVIEW
    )
    # The "it actually failed" path stays available, and only that.
    assert (
        next_status(ApplicationStatus.SUBMISSION_UNCERTAIN, ApplicationEvent.REJECT)
        is ApplicationStatus.REJECTED
    )
    assert set(edges) == {
        ApplicationEvent.SUBMISSION_CONFIRMED,
        ApplicationEvent.RETRY,
        ApplicationEvent.REJECT,
    }


def test_submission_confirmed_is_legal_from_exactly_two_statuses() -> None:
    """A confirmation artefact is meaningful only where one can exist.

    `SUBMITTING` is the engine's own verified confirmation; `SUBMISSION_UNCERTAIN`
    is the candidate's. Every other status - `READY_FOR_REVIEW` above all -
    refusing it is what stops a review being confirmed into a send.
    """
    legal = [
        status
        for status in ApplicationStatus
        if can_transition(status, ApplicationEvent.SUBMISSION_CONFIRMED)
    ]

    assert set(legal) == {
        ApplicationStatus.SUBMITTING,
        ApplicationStatus.SUBMISSION_UNCERTAIN,
    }


def test_no_status_can_retry_straight_back_into_a_submission() -> None:
    """Every `RETRY` edge lands somewhere the submit gate still guards.

    A retry must not be able to re-enter `SUBMITTING`: the one status that
    leads to a click is reached only through review, and an approval the
    submit call carries itself.
    """
    for current, events in TRANSITIONS.items():
        target = events.get(ApplicationEvent.RETRY)
        assert target is not ApplicationStatus.SUBMITTING, (
            f"{current.value} retries straight into a submission"
        )


def test_submitted_is_still_terminal() -> None:
    """The confirm edge lands in a state with no way out of it.

    A confirmed application cannot be confirmed again, retried, or rejected:
    one artefact, one status, and the double-submit guard's floor.
    """
    assert TRANSITIONS[ApplicationStatus.SUBMITTED] == {}
    for event in ApplicationEvent:
        assert not can_transition(ApplicationStatus.SUBMITTED, event)
        with pytest.raises(PermanentError):
            next_status(ApplicationStatus.SUBMITTED, event)


def test_an_uncertain_submission_cannot_be_skipped_or_failed() -> None:
    """Uncertainty has its own two edges; calling it resolved is refused.

    `SKIP` and `FAIL` both assert a fact nobody has: that the application
    was declined, or that it failed. What is true is that nobody knows,
    which is exactly what `SUBMISSION_UNCERTAIN` says.
    """
    for event in (
        ApplicationEvent.SKIP,
        ApplicationEvent.FAIL,
        ApplicationEvent.USER_APPROVED,
    ):
        with pytest.raises(PermanentError) as exc:
            next_status(ApplicationStatus.SUBMISSION_UNCERTAIN, event)
        assert exc.value.details["current_status"] == "SUBMISSION_UNCERTAIN"
