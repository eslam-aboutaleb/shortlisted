"""The dry run's stop, in the transition table (plan 30, spec §43).

An opt-in dry run fills the form, screenshots the review page and stops
there. The status it stops in is the whole safety property, so the table
answers for it rather than a branch in the engine:

* `DRY_RUN_COMPLETED` is reached from the two statuses a walk can be in
  when it arrives at the review page, and from nowhere else;
* it is **not** in `SUBMITTABLE_STATES`, so every submit guard - the use
  case's, the run's `can_submit`, the API's refusal - refuses a dry-run
  application without a single check of its own to keep in step;
* it has exactly one edge out, `RETRY`, back to `DISCOVERED`: the real run
  starts from the top of the lifecycle and has to pass review again like
  any other.

`tests/unit/application/application/test_dry_run_submit_gate.py` proves the
same thing from the submit side, with the click counted.
"""

from __future__ import annotations

import pytest

from app.domain.application.state_machine import (
    SUBMITTABLE_STATES,
    TRANSITIONS,
    ApplicationEvent,
    allowed_events,
    can_transition,
    is_terminal,
    next_status,
)
from app.domain.common.errors import PermanentError
from app.domain.ports import ApplicationStatus

pytestmark = pytest.mark.unit

#: The two statuses a walk can be in when it reaches the review page: the
#: ordinary one, where planning left it, and the one a re-fill of an
#: application that already stood at review carries.
REVIEW_STANDING = (ApplicationStatus.PREPARING, ApplicationStatus.READY_FOR_REVIEW)


def _reaches(
    status: ApplicationStatus, events: tuple[ApplicationEvent, ...]
) -> ApplicationStatus:
    """Where `events` leave an application that started in `status`."""
    for event in events:
        status = next_status(status, event)
    return status


# ---------------------------------------------------------------------------
# Where the edge comes from, and where it goes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("start", REVIEW_STANDING)
def test_a_dry_run_is_total_over_the_statuses_a_walk_can_be_at_review(
    start: ApplicationStatus,
) -> None:
    """The engine is never asked to make an illegal move to stop a dry run.

    A walk reaches the review page having planned (`PREPARING`) or re-filling
    an application that already stood there (`READY_FOR_REVIEW`). Both answer
    the dry-run verb, so "stop at the review screenshot" cannot be refused by
    the table for a status the engine can legitimately be in.
    """
    assert (
        next_status(start, ApplicationEvent.DRY_RUN_COMPLETED)
        is ApplicationStatus.DRY_RUN_COMPLETED
    )


def test_only_the_dry_run_verb_produces_the_dry_run_status() -> None:
    """No other event reaches it.

    This is what keeps the status meaningful: a run that ends here ended here
    because it was asked to stop at the review page, and not because some
    unrelated path happened to land there.
    """
    landing = [
        (status, event)
        for status, events in TRANSITIONS.items()
        for event, target in events.items()
        if target is ApplicationStatus.DRY_RUN_COMPLETED
    ]
    assert landing == [
        (status, ApplicationEvent.DRY_RUN_COMPLETED) for status in REVIEW_STANDING
    ]


# ---------------------------------------------------------------------------
# The submit gate, read off the table
# ---------------------------------------------------------------------------


def test_a_dry_run_is_not_a_submittable_state() -> None:
    """The allow-list the submit guards read does not hold the dry-run status.

    `SUBMITTABLE_STATES` is `READY_FOR_REVIEW` and `SUBMITTING`. A dry run
    stops beside review, not in it, which is why the existing guards refuse
    it without being changed.
    """
    assert ApplicationStatus.DRY_RUN_COMPLETED not in SUBMITTABLE_STATES
    assert ApplicationStatus.READY_FOR_REVIEW in SUBMITTABLE_STATES


def test_nothing_can_submit_from_a_dry_run() -> None:
    """Review, approval and the submit verb are all illegal from it."""
    for event in (
        ApplicationEvent.USER_APPROVED,
        ApplicationEvent.START_SUBMITTING,
        ApplicationEvent.SUBMISSION_CONFIRMED,
    ):
        with pytest.raises(PermanentError) as exc:
            next_status(ApplicationStatus.DRY_RUN_COMPLETED, event)
        assert exc.value.details["current_status"] == "DRY_RUN_COMPLETED"
        assert exc.value.details["allowed_events"] == ["retry"]


def test_no_path_out_of_a_dry_run_reaches_a_submission_without_review() -> None:
    """Every way out of a dry run passes review again first.

    The reachable set is walked with `READY_FOR_REVIEW` closed off - no edge
    out of it is followed - so what is left is what a dry run can reach
    *without a fresh review cycle*. `SUBMITTING`, `SUBMITTED` and
    `SUBMISSION_UNCERTAIN` are all outside it: a run that comes out of
    `DRY_RUN_COMPLETED` gets filled again and reviewed again like any other,
    and the same table that produced the artifact enforces that.
    """
    seen: set[ApplicationStatus] = set()
    frontier = [ApplicationStatus.DRY_RUN_COMPLETED]
    while frontier:
        current = frontier.pop()
        if current in seen:
            continue
        seen.add(current)
        if current is ApplicationStatus.READY_FOR_REVIEW:
            continue
        frontier.extend(TRANSITIONS[current].values())

    assert ApplicationStatus.SUBMITTING not in seen
    assert ApplicationStatus.SUBMITTED not in seen
    assert ApplicationStatus.SUBMISSION_UNCERTAIN not in seen


def test_a_dry_run_cannot_be_skipped_or_failed() -> None:
    """A dry run that worked was neither declined nor a failure.

    Both edges would let a candidate file a run that filled the form and
    captured its review page as one that did not happen - and `FAILED` is
    counted as "the agent's to retry" on the dashboard.
    """
    for event in (ApplicationEvent.SKIP, ApplicationEvent.FAIL):
        assert not can_transition(ApplicationStatus.DRY_RUN_COMPLETED, event)


def test_the_one_edge_out_of_a_dry_run_returns_it_to_the_queue() -> None:
    """`RETRY` from a dry run is the real run's beginning.

    It lands in `DISCOVERED` rather than `READY_FOR_REVIEW`: the application
    has to be filled again, which is what makes it a real run rather than a
    re-labelled artifact.
    """
    assert next_status(ApplicationStatus.DRY_RUN_COMPLETED, ApplicationEvent.RETRY) is (
        ApplicationStatus.DISCOVERED
    )
    assert is_terminal(ApplicationStatus.DRY_RUN_COMPLETED) is False
    assert allowed_events(ApplicationStatus.DRY_RUN_COMPLETED) == (
        ApplicationEvent.RETRY,
    )


def test_a_dry_run_is_reachable_from_discovered() -> None:
    """A status nothing can reach would be dead code or a typo.

    The existing reachability test walks the same graph for every member; the
    dry run's path is spelled out here so the *order* it is reached in is
    pinned too - at the review page, after the form is filled.
    """
    path = (
        ApplicationEvent.START_PLANNING,
        ApplicationEvent.START_GATHERING,
        ApplicationEvent.START_GENERATING,
        ApplicationEvent.START_VALIDATING,
        ApplicationEvent.START_PREPARING,
        ApplicationEvent.DRY_RUN_COMPLETED,
    )
    assert _reaches(ApplicationStatus.DISCOVERED, path) is (
        ApplicationStatus.DRY_RUN_COMPLETED
    )
