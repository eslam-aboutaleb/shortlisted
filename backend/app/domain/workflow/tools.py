"""Safe tool capabilities for application orchestration.

The model may help choose the next operation, but it never defines the
application policy. This module publishes the bounded tools available to an
orchestrator and derives the allowed next action from durable application
state, mode, and user input requirements.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from app.domain.common.errors import PermanentError
from app.domain.ports import ApplicationStatus, OperationMode


class ToolName(StrEnum):
    """Operations an orchestrator may request."""

    DISCOVER_JOBS = "discover_jobs"
    PREPARE_APPLICATION = "prepare_application"
    FILL_APPLICATION = "fill_application"
    REQUEST_USER_INPUT = "request_user_input"
    SUBMIT_APPLICATION = "submit_application"
    WAIT = "wait"


@dataclass(frozen=True, slots=True)
class ToolCapability:
    """The LLM-facing description of one bounded operation."""

    name: ToolName
    description: str
    requires_browser: bool = False
    requires_user_confirmation: bool = False

    def as_schema(self) -> dict[str, object]:
        """Return a provider-neutral function-tool description."""
        return {
            "name": self.name.value,
            "description": self.description,
            "requires_browser": self.requires_browser,
            "requires_user_confirmation": self.requires_user_confirmation,
        }


@dataclass(frozen=True, slots=True)
class WorkflowContext:
    """Facts the planner is allowed to use when selecting a next tool."""

    mode: OperationMode
    status: ApplicationStatus | None = None
    needs_user_input: bool = False
    approved: bool = False


@dataclass(frozen=True, slots=True)
class ToolDecision:
    """A bounded next action and the reason it was selected."""

    capability: ToolCapability
    reason: str


CAPABILITIES: Final[tuple[ToolCapability, ...]] = (
    ToolCapability(
        name=ToolName.DISCOVER_JOBS,
        description="Search configured job sources and score postings against the CV.",
    ),
    ToolCapability(
        name=ToolName.PREPARE_APPLICATION,
        description="Build a reviewable, CV-grounded application plan without opening a browser.",
    ),
    ToolCapability(
        name=ToolName.FILL_APPLICATION,
        description="Open the supported ATS and fill the application to its review page.",
        requires_browser=True,
    ),
    ToolCapability(
        name=ToolName.REQUEST_USER_INPUT,
        description="Pause and ask the candidate for an OTP, unknown answer, or decision.",
    ),
    ToolCapability(
        name=ToolName.SUBMIT_APPLICATION,
        description="Request submission of an approved application and verify confirmation.",
        requires_browser=True,
        requires_user_confirmation=True,
    ),
    ToolCapability(
        name=ToolName.WAIT,
        description="Wait for a submission result; there is nothing to call.",
    ),
)


#: The modes that may open a browser to fill a form.
#:
#: An allow-list, mirroring the one the state machine uses to restrict
#: submission (`SUBMITTING_MODES`) and the execution engine's `BROWSER_MODES`
#: - which this module cannot import, because the domain layer depends on
#: nothing outside itself. Same shape for the same reason: a mode added
#: later is refused here until somebody deliberately widens this set,
#: instead of silently gaining a browser it was never granted.
FILLING_MODES: Final[frozenset[OperationMode]] = frozenset(
    {OperationMode.FILL_ONLY, OperationMode.REVIEW_AND_SUBMIT, OperationMode.AUTOPILOT}
)


def capabilities() -> tuple[ToolCapability, ...]:
    """Return the immutable tool catalog exposed to the model."""
    return CAPABILITIES


def _capability(name: ToolName) -> ToolCapability:
    return next(capability for capability in CAPABILITIES if capability.name is name)


def choose_next_tool(context: WorkflowContext) -> ToolDecision:  # noqa: PLR0911, PLR0912
    """Choose the only safe next operation for the current workflow facts.

    This is deliberately deterministic. An LLM may select among the returned
    capabilities in a higher-level adapter, but it cannot bypass this policy
    or turn a missing approval into a submission.

    The mode ladder gates every browser-touching decision, the same way it
    gates submission: a mode that may not open a browser is answered with a
    reason, not handed a `FILL_APPLICATION` it must refuse later. A status
    whose only honest answer is "wait" is answered, never raised - this is
    policy, and policy answers.
    """
    if context.needs_user_input:
        return ToolDecision(
            capability=_capability(ToolName.REQUEST_USER_INPUT),
            reason="the application is paused until the candidate provides input",
        )

    if context.status is None:
        if context.mode is OperationMode.SEARCH_ONLY:
            return ToolDecision(
                capability=_capability(ToolName.DISCOVER_JOBS),
                reason="search-only mode may discover and score jobs",
            )
        return ToolDecision(
            capability=_capability(ToolName.PREPARE_APPLICATION),
            reason="the application has no execution state yet",
        )

    if context.status is ApplicationStatus.READY_FOR_REVIEW:
        if context.mode is OperationMode.REVIEW_AND_SUBMIT and context.approved:
            return ToolDecision(
                capability=_capability(ToolName.SUBMIT_APPLICATION),
                reason="the candidate approved the review and the mode permits submission",
            )
        if context.mode is OperationMode.AUTOPILOT:
            # The approval AUTOPILOT waives is the per-application one; the
            # guardrails that replace it live in the submission controller,
            # not here, so this policy cannot waive them too.
            return ToolDecision(
                capability=_capability(ToolName.SUBMIT_APPLICATION),
                reason=(
                    "AUTOPILOT mode submits without a per-application approval; "
                    "the submission controller's guardrails apply"
                ),
            )
        if context.mode is OperationMode.FILL_ONLY:
            # FILL_ONLY's own reason: the mode fills the form and stops, so
            # the truthful answer is not "an approval is missing" - one could
            # never arrive - but that the candidate reviews by hand. Naming
            # the mode is what keeps a submission from being advertised to a
            # fill-only run at all.
            return ToolDecision(
                capability=_capability(ToolName.REQUEST_USER_INPUT),
                reason=(
                    "FILL_ONLY mode fills the form and never submits: "
                    "the candidate reviews what was filled by hand"
                ),
            )
        return ToolDecision(
            capability=_capability(ToolName.REQUEST_USER_INPUT),
            reason="submission is not permitted in this mode; the candidate reviews by hand",
        )

    if context.status in {
        ApplicationStatus.DISCOVERED,
        ApplicationStatus.PLANNING,
        ApplicationStatus.GATHERING_CONTEXT,
        ApplicationStatus.GENERATING_ANSWERS,
        ApplicationStatus.VALIDATING,
    }:
        return ToolDecision(
            capability=_capability(ToolName.PREPARE_APPLICATION),
            reason="the application is still being planned or validated",
        )

    if context.status is ApplicationStatus.PREPARING:
        # The mode ladder applies to filling exactly as it applies to
        # submitting: a mode that may not open a browser is told so, rather
        # than handed a `FILL_APPLICATION` decision it must refuse later.
        if context.mode in FILLING_MODES:
            return ToolDecision(
                capability=_capability(ToolName.FILL_APPLICATION),
                reason="the validated plan is ready for supported browser filling",
            )
        return ToolDecision(
            capability=_capability(ToolName.REQUEST_USER_INPUT),
            reason=(
                f"{context.mode.value} mode may not open a browser: "
                "the plan is ready for the candidate to review"
            ),
        )

    if context.status is ApplicationStatus.SUBMITTING:
        # Answered, not raised: the next-tool route is advisory, and a
        # `PermanentError` out of a read-only endpoint is a 422 nobody can
        # act on. The honest answer is that there is nothing to call - the
        # result of the submission is already being decided.
        return ToolDecision(
            capability=_capability(ToolName.WAIT),
            reason="submission is already in progress; wait for its result",
        )

    if context.status is ApplicationStatus.SUBMITTED:
        return ToolDecision(
            capability=_capability(ToolName.WAIT),
            reason=(
                "the application has already reached a submission outcome; "
                "there is nothing to call and no automatic retry"
            ),
        )

    if context.status is ApplicationStatus.SUBMISSION_UNCERTAIN:
        # Two reachable edges back this request now: the candidate's own
        # confirmation artefact goes to `SUBMITTED`, and retry returns the
        # application to review. Neither is taken from here - this route is
        # advisory, and the decision is the candidate's (state_machine.py).
        return ToolDecision(
            capability=_capability(ToolName.REQUEST_USER_INPUT),
            reason=(
                "submission could not be verified; the candidate must confirm "
                "what happened or ask for a fresh review cycle"
            ),
        )

    if context.status in {
        ApplicationStatus.FAILED,
        ApplicationStatus.BLOCKED,
        ApplicationStatus.SKIPPED,
        ApplicationStatus.USER_DECLINED,
    }:
        return ToolDecision(
            capability=_capability(ToolName.REQUEST_USER_INPUT),
            reason="the application cannot continue until the candidate decides whether to retry",
        )

    raise PermanentError(
        "the application state has no safe orchestration action",
        details={"status": context.status.value},
    )


__all__ = [
    "CAPABILITIES",
    "ToolCapability",
    "ToolDecision",
    "ToolName",
    "WorkflowContext",
    "capabilities",
    "choose_next_tool",
]
