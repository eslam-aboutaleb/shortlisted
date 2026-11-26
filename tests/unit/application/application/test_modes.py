"""Dry-run modes (spec §43, §29).

The vocabulary is the four modes §43 defines, as a ladder of
increasing capability: `SEARCH_ONLY`, `PREPARE_ONLY`, `FILL_ONLY`,
`REVIEW_AND_SUBMIT`. They were absent from the domain until the
application engine, and their arrival is what makes the submission
guard an allow-list rather than a deny-list.

What these tests establish is the safety claim end to end: every mode
except the last is refused at the submission gate, a prepare-only run
reaches `READY_FOR_REVIEW` and stops there, and `SUBMITTED` is
reachable only from `SUBMITTING` by a confirmed submission. The
planner's own predicate is checked against the state machine for
every mode member, so the two cannot drift apart.
"""

from __future__ import annotations

import pytest

from app.application.application.planner import (
    SUBMITTING_MODES,
    ApplicationPlan,
    assert_plan_may_submit,
    mode_allows_submission,
)
from app.domain.application.state_machine import (
    SUBMITTABLE_STATES,
    TERMINAL_STATES,
    TRANSITIONS,
    ApplicationEvent,
    TransitionRequest,
    assert_mode_allows_submission,
    next_status,
)
from app.domain.common.errors import PermanentError
from app.domain.common.ids import ApplicationId, CandidateId, JobId
from app.domain.ports import ApplicationStatus, OperationMode

pytestmark = pytest.mark.unit

#: The events that carry an application from discovery to review.
TO_REVIEW: tuple[ApplicationEvent, ...] = (
    ApplicationEvent.START_PLANNING,
    ApplicationEvent.START_GATHERING,
    ApplicationEvent.START_GENERATING,
    ApplicationEvent.START_VALIDATING,
    ApplicationEvent.START_PREPARING,
    ApplicationEvent.READY_FOR_REVIEW,
)


def _run_to_review() -> ApplicationStatus:
    """The furthest a run can get on the planning events alone."""
    status = ApplicationStatus.DISCOVERED
    for event in TO_REVIEW:
        status = next_status(status, event)
    return status


def _permits_submission(mode: OperationMode) -> bool:
    """Whether the state machine's guard lets `mode` submit."""
    try:
        assert_mode_allows_submission(mode)
    except PermanentError:
        return False
    return True


# ---------------------------------------------------------------------------
# The vocabulary
# ---------------------------------------------------------------------------


def test_all_five_operation_modes_are_implemented() -> None:
    """The ladder §43 defines, plus the opt-in top rung, with none invented."""
    assert {mode.value for mode in OperationMode} == {
        "SEARCH_ONLY",
        "PREPARE_ONLY",
        "FILL_ONLY",
        "REVIEW_AND_SUBMIT",
        "AUTOPILOT",
    }


def test_the_modes_are_ordered_by_how_much_they_may_do() -> None:
    """Each mode is strictly more capable than the one before it.

    The order is the spec's, so the guard can be read as "the last
    mode only" rather than as an arbitrary membership test.
    """
    assert [mode.value for mode in OperationMode] == [
        "SEARCH_ONLY",
        "PREPARE_ONLY",
        "FILL_ONLY",
        "REVIEW_AND_SUBMIT",
        "AUTOPILOT",
    ]


def test_prepare_only_is_the_default_a_transition_request_carries() -> None:
    request = TransitionRequest(
        application_id=ApplicationId("app-1"),
        candidate_id=CandidateId("candidate-1"),
        event=ApplicationEvent.START_PLANNING,
    )

    assert request.mode is OperationMode.PREPARE_ONLY


# ---------------------------------------------------------------------------
# The guard
# ---------------------------------------------------------------------------


def test_prepare_only_raises_at_the_submission_gate() -> None:
    with pytest.raises(PermanentError) as exc:
        assert_mode_allows_submission(OperationMode.PREPARE_ONLY)

    assert "PREPARE_ONLY" in str(exc.value)
    assert "REVIEW_AND_SUBMIT" in str(exc.value)
    assert exc.value.details["mode"] == "PREPARE_ONLY"


def test_review_and_submit_passes_the_submission_gate() -> None:
    assert assert_mode_allows_submission(OperationMode.REVIEW_AND_SUBMIT) is None


def test_only_review_and_submit_and_autopilot_are_submitting_modes() -> None:
    # AUTOPILOT's addition was the deliberate widening the allow-list
    # demands: the mode carries its own guardrails in the submission
    # controller (opt-in config, daily cap, audit log, dry-run).
    assert (
        frozenset({OperationMode.REVIEW_AND_SUBMIT, OperationMode.AUTOPILOT})
        == SUBMITTING_MODES
    )
    assert not mode_allows_submission(OperationMode.PREPARE_ONLY)
    assert mode_allows_submission(OperationMode.REVIEW_AND_SUBMIT)
    assert mode_allows_submission(OperationMode.AUTOPILOT)


def test_autopilot_passes_the_submission_gate() -> None:
    assert assert_mode_allows_submission(OperationMode.AUTOPILOT) is None


@pytest.mark.parametrize(
    "mode",
    [
        OperationMode.SEARCH_ONLY,
        OperationMode.PREPARE_ONLY,
        OperationMode.FILL_ONLY,
    ],
)
def test_every_mode_but_the_last_is_refused_at_the_gate(mode: OperationMode) -> None:
    """The guard is an allow-list, so a new mode is refused by default.

    A deny-list ("block PREPARE_ONLY") would have started permitting
    `SEARCH_ONLY` and `FILL_ONLY` the moment they were added. This
    is the test that says the next mode added is refused too, until
    somebody deliberately widens `SUBMITTING_MODES`.
    """
    with pytest.raises(PermanentError) as exc:
        assert_mode_allows_submission(mode)

    assert mode.value in str(exc.value)
    assert exc.value.details["mode"] == mode.value
    assert mode not in SUBMITTING_MODES
    assert not mode_allows_submission(mode)


def test_a_fill_only_run_may_never_reach_submitting() -> None:
    """Filling the form is not consent to submit it.

    The gap this closes: with only two modes, `FILL_ONLY` could not
    be requested and the guard's single deny-list entry was
    sufficient. A fill-only run that reached `SUBMITTING` would be
    the exact failure the human review gate exists to prevent.
    """
    plan = ApplicationPlan(job_id=JobId("job-1"), mode=OperationMode.FILL_ONLY)

    assert not plan.may_submit
    with pytest.raises(PermanentError, match="FILL_ONLY"):
        assert_plan_may_submit(plan)


def test_a_search_only_run_may_never_reach_submitting() -> None:
    """Search-only never opens a browser, so it cannot submit either."""
    plan = ApplicationPlan(job_id=JobId("job-1"), mode=OperationMode.SEARCH_ONLY)

    assert not plan.may_submit
    with pytest.raises(PermanentError, match="SEARCH_ONLY"):
        assert_plan_may_submit(plan)


def test_the_planner_predicate_agrees_with_the_state_machine_for_every_mode() -> None:
    """Two implementations of one rule, held in step by this test.

    The planner needs to ask the question before it starts any work; the
    state machine is the authority. A third mode added to the vocabulary
    would leave exactly one of the two wrong until this fails.
    """
    for mode in OperationMode:
        assert mode_allows_submission(mode) is _permits_submission(mode)


# ---------------------------------------------------------------------------
# End to end
# ---------------------------------------------------------------------------


def test_a_prepare_only_run_reaches_review_and_stops_there() -> None:
    status = _run_to_review()

    assert status is ApplicationStatus.READY_FOR_REVIEW
    assert status in SUBMITTABLE_STATES
    # The status a review screen shows is the whole promise: prepared,
    # never submitted.
    assert status is not ApplicationStatus.SUBMITTED
    assert status is not ApplicationStatus.SUBMITTING


def test_a_prepare_only_run_cannot_cross_the_submission_gate() -> None:
    """The gate is the mode guard, not the table.

    `USER_APPROVED` would move a review into submitting, which is why
    the guard runs before the event is applied: with the guard in
    front, the status never leaves review.
    """
    status = _run_to_review()

    assert (
        next_status(status, ApplicationEvent.USER_APPROVED)
        is ApplicationStatus.SUBMITTING
    )
    with pytest.raises(PermanentError, match="PREPARE_ONLY"):
        assert_mode_allows_submission(OperationMode.PREPARE_ONLY)

    assert _run_to_review() is ApplicationStatus.READY_FOR_REVIEW


def test_review_and_submit_reaches_submitted_only_through_a_confirmed_submit() -> None:
    assert_mode_allows_submission(OperationMode.REVIEW_AND_SUBMIT)

    approved = next_status(_run_to_review(), ApplicationEvent.USER_APPROVED)
    unverified = next_status(approved, ApplicationEvent.SUBMISSION_UNVERIFIED)
    confirmed = next_status(approved, ApplicationEvent.SUBMISSION_CONFIRMED)

    assert approved is ApplicationStatus.SUBMITTING
    assert unverified is ApplicationStatus.SUBMISSION_UNCERTAIN
    assert confirmed is ApplicationStatus.SUBMITTED


def test_no_path_in_the_table_reaches_submitted_outside_a_confirmation() -> None:
    into_submitted = [
        (current, event)
        for current, events in TRANSITIONS.items()
        for event, target in events.items()
        if target is ApplicationStatus.SUBMITTED
    ]

    assert into_submitted == [
        (ApplicationStatus.SUBMITTING, ApplicationEvent.SUBMISSION_CONFIRMED),
        (ApplicationStatus.SUBMISSION_UNCERTAIN, ApplicationEvent.SUBMISSION_CONFIRMED),
    ]
    # Both edges are confirmation-gated: no other event, from no other
    # status, may move an application into `SUBMITTED`. The second edge
    # only exists because the candidate carried the artefact themselves.
    for _status, event in into_submitted:
        assert event is ApplicationEvent.SUBMISSION_CONFIRMED
    assert ApplicationStatus.SUBMITTED in TERMINAL_STATES
    assert TRANSITIONS[ApplicationStatus.SUBMITTED] == {}


def test_a_prepare_only_plan_refuses_to_offer_submission() -> None:
    plan = ApplicationPlan(job_id=JobId("job-1"), mode=OperationMode.PREPARE_ONLY)

    assert not plan.may_submit
    with pytest.raises(PermanentError) as exc:
        assert_plan_may_submit(plan)

    assert "PREPARE_ONLY" in str(exc.value)
    assert exc.value.details["mode"] == "PREPARE_ONLY"
    assert exc.value.details["job_id"] == "job-1"


def test_a_review_and_submit_plan_may_be_submitted_once_reviewed() -> None:
    plan = ApplicationPlan(job_id=JobId("job-1"), mode=OperationMode.REVIEW_AND_SUBMIT)

    assert plan.may_submit
    assert assert_plan_may_submit(plan) is plan
    assert_mode_allows_submission(plan.mode)
