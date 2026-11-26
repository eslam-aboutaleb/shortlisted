from __future__ import annotations

import pytest

from app.domain.ports import ApplicationStatus, OperationMode
from app.domain.workflow.tools import (
    ToolName,
    WorkflowContext,
    capabilities,
    choose_next_tool,
)

pytestmark = pytest.mark.unit


def test_search_only_exposes_discovery() -> None:
    decision = choose_next_tool(WorkflowContext(mode=OperationMode.SEARCH_ONLY))

    assert decision.capability.name is ToolName.DISCOVER_JOBS
    assert not decision.capability.requires_browser


def test_pause_always_requests_candidate_input() -> None:
    decision = choose_next_tool(
        WorkflowContext(
            mode=OperationMode.FILL_ONLY,
            status=ApplicationStatus.READY_FOR_REVIEW,
            needs_user_input=True,
        )
    )

    assert decision.capability.name is ToolName.REQUEST_USER_INPUT


def test_submission_requires_review_and_explicit_approval() -> None:
    waiting = choose_next_tool(
        WorkflowContext(
            mode=OperationMode.REVIEW_AND_SUBMIT,
            status=ApplicationStatus.READY_FOR_REVIEW,
        )
    )
    approved = choose_next_tool(
        WorkflowContext(
            mode=OperationMode.REVIEW_AND_SUBMIT,
            status=ApplicationStatus.READY_FOR_REVIEW,
            approved=True,
        )
    )

    assert waiting.capability.name is ToolName.REQUEST_USER_INPUT
    assert approved.capability.name is ToolName.SUBMIT_APPLICATION
    assert approved.capability.requires_user_confirmation


def test_prepare_only_cannot_select_submission() -> None:
    decision = choose_next_tool(
        WorkflowContext(
            mode=OperationMode.PREPARE_ONLY,
            status=ApplicationStatus.READY_FOR_REVIEW,
            approved=True,
        )
    )

    assert decision.capability.name is ToolName.REQUEST_USER_INPUT


def test_fill_only_at_review_has_its_own_reason_and_never_advertises_submission() -> (
    None
):
    """The mode itself is the answer, not a missing approval.

    The old reason ("submission requires an explicit candidate approval")
    implied that an approval could unlock a submission in `FILL_ONLY`. It
    cannot: the mode fills the form and stops, so the honest next action is
    the candidate reviewing what was filled by hand.
    """
    decision = choose_next_tool(
        WorkflowContext(
            mode=OperationMode.FILL_ONLY,
            status=ApplicationStatus.READY_FOR_REVIEW,
            approved=True,
        )
    )

    assert decision.capability.name is ToolName.REQUEST_USER_INPUT
    assert "FILL_ONLY" in decision.reason
    assert "approval" not in decision.reason.lower()


def test_a_mode_that_may_not_open_a_browser_is_not_offered_a_fill() -> None:
    """The mode ladder applies to filling, as it applies to submitting.

    `PREPARING` used to return `FILL_APPLICATION` in every mode, which told
    a `PREPARE_ONLY` orchestrator to open a browser it may never open.
    """
    for mode in (OperationMode.PREPARE_ONLY, OperationMode.SEARCH_ONLY):
        decision = choose_next_tool(
            WorkflowContext(mode=mode, status=ApplicationStatus.PREPARING)
        )

        assert decision.capability.name is ToolName.REQUEST_USER_INPUT
        assert mode.value in decision.reason


def test_a_browsing_mode_is_offered_the_fill() -> None:
    for mode in (OperationMode.FILL_ONLY, OperationMode.REVIEW_AND_SUBMIT):
        decision = choose_next_tool(
            WorkflowContext(mode=mode, status=ApplicationStatus.PREPARING)
        )

        assert decision.capability.name is ToolName.FILL_APPLICATION
        assert decision.capability.requires_browser


def test_submission_outcomes_answer_instead_of_raising() -> None:
    """An advisory route must answer, not 422.

    A `SUBMITTING` or `SUBMITTED` application has nothing for an
    orchestrator to call, so the policy says so with a wait decision
    rather than raising out of a read-only route.
    """
    submitting = choose_next_tool(
        WorkflowContext(
            mode=OperationMode.REVIEW_AND_SUBMIT, status=ApplicationStatus.SUBMITTING
        )
    )
    submitted = choose_next_tool(
        WorkflowContext(
            mode=OperationMode.REVIEW_AND_SUBMIT, status=ApplicationStatus.SUBMITTED
        )
    )

    assert submitting.capability.name is ToolName.WAIT
    assert "wait" in submitting.reason.lower()
    assert submitting.capability.requires_browser is False
    assert submitted.capability.name is ToolName.WAIT
    assert "no automatic retry" in submitted.reason.lower()


def test_an_uncertain_submission_asks_the_candidate_to_resolve_it() -> None:
    """The request-user-input that now has edges behind it."""
    decision = choose_next_tool(
        WorkflowContext(
            mode=OperationMode.REVIEW_AND_SUBMIT,
            status=ApplicationStatus.SUBMISSION_UNCERTAIN,
        )
    )

    assert decision.capability.name is ToolName.REQUEST_USER_INPUT
    assert "confirm" in decision.reason.lower()


def test_failed_application_waits_for_a_candidate_retry_decision() -> None:
    decision = choose_next_tool(
        WorkflowContext(
            mode=OperationMode.REVIEW_AND_SUBMIT,
            status=ApplicationStatus.FAILED,
        )
    )

    assert decision.capability.name is ToolName.REQUEST_USER_INPUT


def test_preparing_application_can_fill_the_supported_browser() -> None:
    decision = choose_next_tool(
        WorkflowContext(
            mode=OperationMode.FILL_ONLY,
            status=ApplicationStatus.PREPARING,
        )
    )

    assert decision.capability.name is ToolName.FILL_APPLICATION


def test_catalog_is_provider_neutral() -> None:
    names = {capability.name for capability in capabilities()}

    assert names == set(ToolName)
