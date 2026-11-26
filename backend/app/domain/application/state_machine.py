"""Application lifecycle: the state machine and the transition table.

This is the load-bearing invariant of the whole system.
LangGraph checkpoints and `applications.status` could disagree, and when they
do the user gets a double submission or a silently lost application. So:

* `TRANSITIONS` is a total, typed function table - the only place a status
  change is defined.
* `ApplicationStateMachine.transition()` is the only code allowed to write
  `applications.status`. LangGraph nodes and command handlers call it; nothing
  else assigns a status.
* Graph state is a *cache* of execution position. On resume the status is
  re-asserted from Postgres, never from the checkpoint.
* Terminal states have no outgoing transitions, so a finished application
  cannot be resurrected by a late event.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from app.domain.common.errors import PermanentError
from app.domain.common.ids import ApplicationId, CandidateId
from app.domain.ports import ApplicationStatus, Event, OperationMode


class ApplicationEvent(StrEnum):
    """Alias kept so callers can import the vocabulary from one place."""

    START_PLANNING = Event.START_PLANNING
    START_GATHERING = Event.START_GATHERING
    START_GENERATING = Event.START_GENERATING
    START_VALIDATING = Event.START_VALIDATING
    START_PREPARING = Event.START_PREPARING
    READY_FOR_REVIEW = Event.READY_FOR_REVIEW
    DRY_RUN_COMPLETED = Event.DRY_RUN_COMPLETED
    USER_APPROVED = Event.USER_APPROVED
    START_SUBMITTING = Event.START_SUBMITTING
    SUBMISSION_CONFIRMED = Event.SUBMISSION_CONFIRMED
    REJECT = Event.REJECT
    MARK_DUPLICATE = Event.MARK_DUPLICATE
    EXPIRE = Event.EXPIRE
    FAIL = Event.FAIL
    BLOCK = Event.BLOCK
    SKIP = Event.SKIP
    USER_DECLINED = Event.USER_DECLINED
    RETRY = Event.RETRY
    SUBMISSION_UNVERIFIED = Event.SUBMISSION_UNVERIFIED


#: ``TRANSITIONS[current][event] -> next``.
#:
#: Read it as the whole lifecycle. `SUBMITTED` is a state only an *artefact*
#: reaches, from two places: `SUBMITTING` when the submission controller has
#: verified the vendor's confirmation, and `SUBMISSION_UNCERTAIN` when the
#: candidate has supplied one themselves. Both carry proof -
#: `compare_and_set_submitted` writes `SUBMITTED` and its evidence in one
#: statement - and neither is ever assumed. That is what makes the edge safe
#: to run in `PREPARE_ONLY`: the status alone forbids the click, and every
#: route into `SUBMITTING` passes the mode gate.
#:
#: `SUBMISSION_UNCERTAIN` is not a dead end, and it is not a resolution
#: either: it is the question "what actually happened?", with exactly three
#: edges out of it, all of them the candidate's:
#:
#: * `SUBMISSION_CONFIRMED` - the candidate's own confirmation artefact,
#:   what the vendor told them - to `SUBMITTED`;
#: * `RETRY` - to `READY_FOR_REVIEW`, for a *fresh review cycle* rather
#:   than a second attempt at the same click, and never automatic;
#: * `REJECT` - "it actually failed", to `REJECTED`.
#:
#: Nothing else is legal from that status: `FAIL` would answer the
#: uncertainty, and `SKIP` would call it resolved.
#:
#: `DRY_RUN_COMPLETED` is the other rest state a *working* run reaches: the
#: form was filled, the review page was screenshotted, and the click never
#: happened. It is reached from `PREPARING` and from `READY_FOR_REVIEW` -
#: the two statuses a walk can be in when it arrives at the review page -
#: and it is deliberately absent from `SUBMITTABLE_STATES`, so the dry-run
#: stop is enforced by the same table that enforces the review gate rather
#: than by a second check that could disagree with it.
TRANSITIONS: Final[dict[ApplicationStatus, dict[ApplicationEvent, ApplicationStatus]]] = {
    ApplicationStatus.DISCOVERED: {
        ApplicationEvent.START_PLANNING: ApplicationStatus.PLANNING,
        ApplicationEvent.SKIP: ApplicationStatus.SKIPPED,
        ApplicationEvent.BLOCK: ApplicationStatus.BLOCKED,
        ApplicationEvent.EXPIRE: ApplicationStatus.EXPIRED,
        ApplicationEvent.FAIL: ApplicationStatus.FAILED,
        ApplicationEvent.MARK_DUPLICATE: ApplicationStatus.DUPLICATE,
        ApplicationEvent.REJECT: ApplicationStatus.REJECTED,
    },
    ApplicationStatus.PLANNING: {
        ApplicationEvent.START_GATHERING: ApplicationStatus.GATHERING_CONTEXT,
        ApplicationEvent.SKIP: ApplicationStatus.SKIPPED,
        ApplicationEvent.BLOCK: ApplicationStatus.BLOCKED,
        ApplicationEvent.EXPIRE: ApplicationStatus.EXPIRED,
        ApplicationEvent.FAIL: ApplicationStatus.FAILED,
        ApplicationEvent.REJECT: ApplicationStatus.REJECTED,
    },
    ApplicationStatus.GATHERING_CONTEXT: {
        ApplicationEvent.START_GENERATING: ApplicationStatus.GENERATING_ANSWERS,
        ApplicationEvent.SKIP: ApplicationStatus.SKIPPED,
        ApplicationEvent.BLOCK: ApplicationStatus.BLOCKED,
        ApplicationEvent.EXPIRE: ApplicationStatus.EXPIRED,
        ApplicationEvent.FAIL: ApplicationStatus.FAILED,
        ApplicationEvent.REJECT: ApplicationStatus.REJECTED,
    },
    ApplicationStatus.GENERATING_ANSWERS: {
        ApplicationEvent.START_VALIDATING: ApplicationStatus.VALIDATING,
        ApplicationEvent.SKIP: ApplicationStatus.SKIPPED,
        ApplicationEvent.BLOCK: ApplicationStatus.BLOCKED,
        ApplicationEvent.EXPIRE: ApplicationStatus.EXPIRED,
        ApplicationEvent.FAIL: ApplicationStatus.FAILED,
        ApplicationEvent.REJECT: ApplicationStatus.REJECTED,
    },
    ApplicationStatus.VALIDATING: {
        ApplicationEvent.START_PREPARING: ApplicationStatus.PREPARING,
        ApplicationEvent.SKIP: ApplicationStatus.SKIPPED,
        ApplicationEvent.BLOCK: ApplicationStatus.BLOCKED,
        ApplicationEvent.EXPIRE: ApplicationStatus.EXPIRED,
        ApplicationEvent.FAIL: ApplicationStatus.FAILED,
        ApplicationEvent.REJECT: ApplicationStatus.REJECTED,
    },
    ApplicationStatus.PREPARING: {
        ApplicationEvent.READY_FOR_REVIEW: ApplicationStatus.READY_FOR_REVIEW,
        ApplicationEvent.DRY_RUN_COMPLETED: ApplicationStatus.DRY_RUN_COMPLETED,
        ApplicationEvent.SKIP: ApplicationStatus.SKIPPED,
        ApplicationEvent.BLOCK: ApplicationStatus.BLOCKED,
        ApplicationEvent.EXPIRE: ApplicationStatus.EXPIRED,
        ApplicationEvent.FAIL: ApplicationStatus.FAILED,
        ApplicationEvent.REJECT: ApplicationStatus.REJECTED,
        ApplicationEvent.USER_DECLINED: ApplicationStatus.USER_DECLINED,
    },
    ApplicationStatus.READY_FOR_REVIEW: {
        ApplicationEvent.USER_APPROVED: ApplicationStatus.SUBMITTING,
        # A dry run asked for on an application that already stands at
        # review - a re-fill after a retry, or a start after a restart -
        # lands here too, so "stop at the review screenshot" is total
        # over both statuses a walk can be in when it gets there. The
        # edge points *away* from `SUBMITTING`, never into it.
        ApplicationEvent.DRY_RUN_COMPLETED: ApplicationStatus.DRY_RUN_COMPLETED,
        ApplicationEvent.USER_DECLINED: ApplicationStatus.USER_DECLINED,
        ApplicationEvent.REJECT: ApplicationStatus.REJECTED,
        ApplicationEvent.SKIP: ApplicationStatus.SKIPPED,
        ApplicationEvent.EXPIRE: ApplicationStatus.EXPIRED,
        ApplicationEvent.FAIL: ApplicationStatus.FAILED,
    },
    #: Where a dry run comes to rest. `SKIP` and `FAIL` are not here: a dry
    #: run that filled a form and screenshotted it did not fail and was not
    #: declined, and either edge would let a candidate file a run that worked
    #: as one that did not. `RETRY` is the one edge out, and it leads back to
    #: `DISCOVERED` - the *real run* starts from the top of the lifecycle and
    #: has to pass review again like any other.
    ApplicationStatus.DRY_RUN_COMPLETED: {
        ApplicationEvent.RETRY: ApplicationStatus.DISCOVERED,
    },
    ApplicationStatus.SUBMITTING: {
        ApplicationEvent.SUBMISSION_CONFIRMED: ApplicationStatus.SUBMITTED,
        ApplicationEvent.SUBMISSION_UNVERIFIED: ApplicationStatus.SUBMISSION_UNCERTAIN,
        ApplicationEvent.FAIL: ApplicationStatus.FAILED,
        ApplicationEvent.BLOCK: ApplicationStatus.BLOCKED,
        ApplicationEvent.EXPIRE: ApplicationStatus.EXPIRED,
        # A crashed submit is retryable; a *confirmed* submit is not, and
        # compare-and-set on submission_token is the second line of defence.
        ApplicationEvent.RETRY: ApplicationStatus.READY_FOR_REVIEW,
    },
    # --- terminal states: present in the table, with no outgoing edges ------
    ApplicationStatus.SUBMITTED: {},
    ApplicationStatus.SUBMISSION_UNCERTAIN: {
        # Candidate-supplied confirmation, never an inference from the page:
        # the browser already said it could not confirm, which is why the
        # application is here. The artefact is what the vendor told the
        # candidate, carried in on the request that applies this edge.
        ApplicationEvent.SUBMISSION_CONFIRMED: ApplicationStatus.SUBMITTED,
        # A fresh review cycle: the run walks the form again from a status
        # the submit gate still guards, rather than a second attempt at the
        # same click. Nothing applies this on its own.
        ApplicationEvent.RETRY: ApplicationStatus.READY_FOR_REVIEW,
        # The "it actually failed" path.
        ApplicationEvent.REJECT: ApplicationStatus.REJECTED,
    },
    ApplicationStatus.REJECTED: {},
    ApplicationStatus.DUPLICATE: {},
    ApplicationStatus.EXPIRED: {},
    ApplicationStatus.FAILED: {
        # A failed application is retryable up to the configured attempt cap.
        ApplicationEvent.RETRY: ApplicationStatus.DISCOVERED,
    },
    ApplicationStatus.BLOCKED: {
        ApplicationEvent.RETRY: ApplicationStatus.DISCOVERED,
    },
    ApplicationStatus.SKIPPED: {
        ApplicationEvent.RETRY: ApplicationStatus.DISCOVERED,
    },
    ApplicationStatus.USER_DECLINED: {
        ApplicationEvent.RETRY: ApplicationStatus.DISCOVERED,
    },
}

#: No outgoing event. Reaching one of these means the run is over.
TERMINAL_STATES: Final[frozenset[ApplicationStatus]] = frozenset(
    status for status, events in TRANSITIONS.items() if not events
)

#: States from which a submission may still be attempted.
SUBMITTABLE_STATES: Final[frozenset[ApplicationStatus]] = frozenset(
    {ApplicationStatus.READY_FOR_REVIEW, ApplicationStatus.SUBMITTING}
)


def next_status(current: ApplicationStatus, event: ApplicationEvent) -> ApplicationStatus:
    """Resolve an event against the table, or raise.

    Pure and total over the table. Raising rather than returning None keeps
    every illegal transition loud: a silent no-op here is how an application
    gets stuck without explanation.
    """
    if event not in set(ApplicationEvent):
        raise PermanentError(f"unknown application event: {event!r}")

    allowed = TRANSITIONS.get(current)
    if allowed is None:
        raise PermanentError(f"unknown application status: {current!r}")

    target = allowed.get(event)
    if target is None:
        raise PermanentError(
            f"illegal transition for application: cannot apply {event.value!r} "
            f"while in {current.value}",
            details={
                "current_status": current.value,
                "event": event.value,
                "allowed_events": sorted(e.value for e in allowed),
                "is_terminal": current in TERMINAL_STATES,
            },
        )
    return target


def can_transition(current: ApplicationStatus, event: ApplicationEvent) -> bool:
    """Whether an event is legal right now, without raising."""
    return event in TRANSITIONS.get(current, {})


def allowed_events(current: ApplicationStatus) -> tuple[ApplicationEvent, ...]:
    """Events legal from `current`, for UI affordances and error messages."""
    return tuple(TRANSITIONS.get(current, {}))


def is_terminal(status: ApplicationStatus) -> bool:
    return status in TERMINAL_STATES


@dataclass(frozen=True, slots=True)
class TransitionRequest:
    """A status change requested by a use case or a LangGraph node."""

    application_id: ApplicationId
    candidate_id: CandidateId
    event: ApplicationEvent
    mode: OperationMode = OperationMode.PREPARE_ONLY
    reason: str | None = None

    def describe(self) -> str:
        base = f"{self.application_id}: {self.event.value}"
        return f"{base} ({self.reason})" if self.reason else base


#: The only modes that may ever reach `SUBMITTED`.
#:
#: Expressed as an allow-list rather than a deny-list on purpose.
#: A deny-list ("block PREPARE_ONLY") silently starts permitting
#: every mode added later, so a newly added mode would be able to
#: submit until someone noticed. Adding a mode must be a
#: deliberate act of widening this set - as `AUTOPILOT` was, with
#: its own guardrails in the submission controller.
SUBMITTING_MODES: Final[frozenset[OperationMode]] = frozenset(
    {OperationMode.REVIEW_AND_SUBMIT, OperationMode.AUTOPILOT}
)


def assert_mode_allows_submission(mode: OperationMode) -> None:
    """Guard the submission gate.

    Every mode except `REVIEW_AND_SUBMIT` and the opt-in `AUTOPILOT`
    is refused. `PREPARE_ONLY` can never reach `SUBMITTING`, whatever
    the UI or a Celery task asks for, and neither can `FILL_ONLY` or
    `SEARCH_ONLY`. `AUTOPILOT` passing this gate does not waive a
    single other check: the submission controller still applies the
    stop gate, the checklist, the daily cap and the audit log.
    """
    if mode not in SUBMITTING_MODES:
        raise PermanentError(
            f"submission is not permitted in {mode.value} mode; "
            "the run must be explicitly started in REVIEW_AND_SUBMIT "
            "or AUTOPILOT mode",
            details={"mode": mode.value},
        )


__all__ = [
    "SUBMITTABLE_STATES",
    "SUBMITTING_MODES",
    "TERMINAL_STATES",
    "TRANSITIONS",
    "ApplicationEvent",
    "OperationMode",
    "TransitionRequest",
    "allowed_events",
    "assert_mode_allows_submission",
    "can_transition",
    "is_terminal",
    "next_status",
]
