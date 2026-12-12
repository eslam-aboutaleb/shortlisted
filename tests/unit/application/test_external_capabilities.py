"""Unit tests for the external catalog and its scope-checked dispatcher."""

from __future__ import annotations

from typing import Any

import pytest

from app.application.capabilities.external import (
    CATALOG,
    ErrorCode,
    ExternalDispatcher,
    ToolError,
    truncate_text,
)


async def _jobs(_: dict[str, Any]) -> dict[str, Any]:
    return {"jobs": []}


def _dispatcher(scopes: list[str]) -> ExternalDispatcher:
    return ExternalDispatcher(granted_scopes=lambda: scopes, handlers={"list_jobs": _jobs})


def test_catalog_submission_is_gated_and_approval_is_never_a_tool() -> None:
    """Submission exists, and only behind its own scope and a fresh confirmation.

    There is no `approve_application`: approval is an act bound to the exact
    snapshot the caller reviewed (confirm + a fresh preview token), never a
    stored permission a tool could reuse. The one tool that changes an
    employer's state is marked destructive so clients render it that way.
    """
    names = {tool.name for tool in CATALOG}
    assert "approve_application" not in names
    destructive = {tool.name for tool in CATALOG if tool.annotations.destructive}
    assert destructive == {"submit_application"}
    submit = next(t for t in CATALOG if t.name == "submit_application")
    assert submit.required_scope == "applications:submit"
    assert submit.input_schema["properties"]["confirm"] == {
        "type": "boolean",
        "enum": [True],
    }
    assert {"confirm", "preview_token"} <= set(submit.input_schema["required"])
    assert next(t for t in CATALOG if t.name == "search_jobs").annotations.open_world


def test_schemas_reject_unexpected_fields_and_identity_arguments() -> None:
    for tool in CATALOG:
        assert tool.input_schema["additionalProperties"] is False
        assert "candidate_id" not in tool.input_schema["properties"]


async def test_discovery_is_filtered_by_scope() -> None:
    assert [t.name for t in await _dispatcher([]).visible_tools()] == ["get_capabilities"]
    # `get_fit_task` is a read: it hands the host agent the candidate's own
    # search terms and a batch of their postings, so jobs:read is the whole
    # grant it needs. The submit half is `submit_fit`, under discovery:write.
    assert {t.name for t in await _dispatcher(["jobs:read"]).visible_tools()} == {
        "get_capabilities",
        "list_jobs",
        "get_job",
        "get_apply_route",
        "get_user_decisions",
        "get_fit_task",
    }


async def test_hidden_tool_is_refused_like_an_unknown_tool() -> None:
    hidden = await _dispatcher([]).call("list_jobs", {})
    unknown = await _dispatcher([]).call("nope", {})
    assert hidden["error"]["code"] == unknown["error"]["code"] == ErrorCode.NOT_FOUND


async def test_scope_removed_between_discovery_and_call_is_honoured() -> None:
    held = ["jobs:read"]
    dispatcher = ExternalDispatcher(granted_scopes=lambda: held, handlers={"list_jobs": _jobs})
    assert any(t.name == "list_jobs" for t in await dispatcher.visible_tools())
    held.clear()
    assert (await dispatcher.call("list_jobs", {}))["error"]["code"] == ErrorCode.NOT_FOUND


@pytest.mark.parametrize(
    "arguments",
    [
        {"limit": 0},
        {"limit": 51},
        {"extra": 1},
        {"candidate_id": "x"},
        {"search": "x" * 201},
    ],
)
async def test_invalid_arguments_are_rejected(arguments: dict[str, Any]) -> None:
    result = await _dispatcher(["jobs:read"]).call("list_jobs", arguments)
    assert result["status"] == "failed"
    assert result["error"]["code"] == ErrorCode.INVALID_ARGUMENTS


async def test_success_uses_the_common_envelope() -> None:
    result = await _dispatcher(["jobs:read"]).call("list_jobs", {"limit": 5})
    assert result == {
        "schema_version": "1.0",
        "status": "succeeded",
        "data": {"jobs": []},
        "operation_id": None,
        "warnings": [],
        "error": None,
    }


async def test_unexpected_exceptions_do_not_leak_details() -> None:
    async def boom(_: dict[str, Any]) -> Any:
        raise RuntimeError("postgres://user:hunter2@db/secret CV text")

    dispatcher = ExternalDispatcher(
        granted_scopes=lambda: ["jobs:read"], handlers={"list_jobs": boom}
    )
    result = await dispatcher.call("list_jobs", {})
    assert result["error"]["code"] == ErrorCode.INTERNAL
    assert "hunter2" not in str(result)
    assert result["error"]["correlation_id"]


async def test_tool_errors_carry_stable_codes_and_retryability() -> None:
    async def unavailable(_: dict[str, Any]) -> Any:
        raise ToolError(ErrorCode.UNAVAILABLE, "try later")

    dispatcher = ExternalDispatcher(
        granted_scopes=lambda: ["jobs:read"], handlers={"list_jobs": unavailable}
    )
    error = (await dispatcher.call("list_jobs", {}))["error"]
    assert (error["code"], error["retryable"]) == ("unavailable", True)


async def test_missing_handler_reports_unavailable() -> None:
    dispatcher = ExternalDispatcher(granted_scopes=lambda: ["jobs:read"])
    assert (await dispatcher.call("get_job", {"job_id": "j"}))["error"]["code"] == "unavailable"


def test_truncate_text_is_bounded() -> None:
    assert truncate_text("abcdef", 3) == ("abc", True)
    assert truncate_text(None) == ("", False)


async def test_each_scope_exposes_only_its_own_tools() -> None:
    async def names(scopes: list[str]) -> set[str]:
        return {t.name for t in await _dispatcher(scopes).visible_tools()} - {"get_capabilities"}

    assert await names(["profile:read"]) == {
        "get_search_preferences",
        "get_profile",
        "get_dashboard_updates",
    }
    # Returning the CV text is its own grant, not a side effect of resumes:write.
    assert "screen_jobs" not in await names(["jobs:read"])
    assert await names(["resumes:evaluate"]) == {
        "get_cv_parse_task",
        "submit_cv_parse",
        "get_rating_task",
        "get_tailoring_task",
        "submit_rating",
        "screen_jobs",
        "get_answer_task",
        "submit_answers",
        "record_cv_facts",
        "answer_pending_questions",
    }
    assert "get_rating_task" not in await names(["resumes:write"])
    assert await names(["applications:read"]) == {
        "list_applications",
        "inspect_application",
        "get_application_review",
        "list_application_answers",
        "get_application_preview",
        "get_application_confirmation",
    }
    assert await names(
        [
            "jobs:read",
            "profile:read",
            "applications:read",
            "operations:read",
            "operations:cancel",
            "discovery:write",
            "campaigns:read",
            "campaigns:write",
            "resumes:write",
            "resumes:evaluate",
            "applications:prepare",
            "applications:write",
            "applications:submit",
            "browser:write",
        ]
    ) == {t.name for t in CATALOG} - {"get_capabilities"}


async def test_application_tools_require_their_scope_on_every_call() -> None:
    dispatcher = _dispatcher(["jobs:read"])
    for name, args in (
        ("inspect_application", {"application_id": "a"}),
        ("get_profile", {}),
    ):
        assert (await dispatcher.call(name, args))["error"]["code"] == ErrorCode.NOT_FOUND


async def test_result_limit_counts_utf8_bytes_and_never_returns_partial_data():
    from app.application.capabilities.external import MAX_RESULT_BYTES

    async def oversized(_):
        return {"private": "界" * (MAX_RESULT_BYTES // 2)}

    dispatcher = ExternalDispatcher(
        granted_scopes=lambda: ["jobs:read"], handlers={"list_jobs": oversized}
    )
    result = await dispatcher.call("list_jobs", {})
    assert result["status"] == "failed" and result["data"] is None
    assert result["error"]["code"] == "policy_blocked"
    assert "界" not in str(result)


async def test_provider_revocation_filters_discovery_and_refuses_previously_visible_calls():
    from unittest.mock import AsyncMock

    available = {"get_capabilities", "list_jobs"}
    handler = AsyncMock(return_value={"jobs": []})

    async def allowed(name):
        return name in available

    dispatcher = ExternalDispatcher(
        granted_scopes=lambda: ["jobs:read"],
        handlers={"list_jobs": handler},
        is_available=allowed,
    )
    assert {tool.name for tool in await dispatcher.visible_tools()} == available
    available.remove("list_jobs")
    # The caller still holds the scope, so the tool's existence is no secret:
    # the call fails as unavailable, never as an unknown tool.
    result = await dispatcher.call("list_jobs", {})
    assert result["error"]["code"] == "unavailable"
    assert result["error"]["message"] == "Tool is currently unavailable."
    assert (await dispatcher.call("get_capabilities", {}))["data"]["tools"] == ["get_capabilities"]
    handler.assert_not_awaited()


async def test_an_unavailable_scoped_tool_explains_why_when_a_reason_is_wired():
    from unittest.mock import AsyncMock

    async def allowed(name):
        return name == "get_capabilities"

    async def reason(name):
        return "its provider is not configured (for example, no model API key is set)"

    dispatcher = ExternalDispatcher(
        granted_scopes=lambda: ["jobs:read"],
        handlers={"list_jobs": AsyncMock(return_value={"jobs": []})},
        is_available=allowed,
        unavailable_reason=reason,
    )
    result = await dispatcher.call("list_jobs", {})
    assert result["error"]["code"] == "unavailable"
    assert "no model API key" in result["error"]["message"]
    # A scope the caller does not hold is still indistinguishable from unknown.
    scoped_out = await _dispatcher([]).call("list_jobs", {})
    assert scoped_out["error"]["code"] == ErrorCode.NOT_FOUND
