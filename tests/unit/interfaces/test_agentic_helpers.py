"""Unit tests for the assistant's guards on model output.

The model's reply is untrusted: every value is clamped to the supported
preference contract before it reaches the browser. These tests pin the
clamping rules, since a leak here would put a model-invented filter or
action in front of the candidate.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError

from app.interfaces.api.routers.agentic import (
    MAX_CONTEXT_CHARS,
    MAX_CONTEXT_MESSAGES,
    AGUIMessage,
    AGUIRunInput,
    AssistantCommand,
    SearchPreferencePatch,
    _clean_strings,
    _event,
    _recent_messages,
    _safe_command,
    _safe_proposal,
)

pytestmark = pytest.mark.unit

FACTS: list[dict[str, Any]] = [
    {"id": "f1", "title": "Built ranking", "category": "project"},
    {"id": "f2", "title": "Led a team", "category": "role"},
]


def test_event_is_one_compact_sse_frame() -> None:
    frame = _event({"type": "RUN_STARTED", "text": "é"})
    assert frame.endswith("\n\n")
    assert frame.startswith("data: ")
    assert json.loads(frame[len("data: ") :]) == {"type": "RUN_STARTED", "text": "é"}
    assert ", " not in frame


def test_clean_strings_trims_dedupes_case_insensitively_and_bounds() -> None:
    cleaned = _clean_strings(["  Cairo ", "cairo", "", "   ", "x" * 300, "Remote"])
    assert cleaned == ["Cairo", "x" * 100, "Remote"]
    assert len(_clean_strings([str(i) for i in range(40)])) == 12


def test_recent_messages_keeps_order_and_truncates_each_message() -> None:
    messages = [
        AGUIMessage(role="user", content="  first  "),
        AGUIMessage(role="assistant", content="second"),
        AGUIMessage(role="user", content="y" * 1_900),
    ]
    selected = _recent_messages(messages)
    assert [m["role"] for m in selected] == ["user", "assistant", "user"]
    assert selected[0]["content"] == "first"
    assert len(selected[2]["content"]) == 1_200


def test_recent_messages_drops_the_oldest_when_over_the_character_budget() -> None:
    messages = [AGUIMessage(role="user", content=f"{i}" * 1_200) for i in range(10)]
    selected = _recent_messages(messages)
    assert sum(len(m["content"]) for m in selected) <= MAX_CONTEXT_CHARS
    assert len(selected) < MAX_CONTEXT_MESSAGES
    # The newest turn always survives.
    assert selected[-1]["content"].startswith("9")


def test_recent_messages_only_looks_at_the_last_ten() -> None:
    messages = [AGUIMessage(role="user", content=f"m{i}") for i in range(12)]
    selected = _recent_messages(messages)
    assert [m["content"] for m in selected] == [f"m{i}" for i in range(2, 12)]


def test_a_proposal_with_nothing_valid_is_dropped() -> None:
    proposal = SearchPreferencePatch(remote_scope="moon", seniority_levels=["WIZARD"])
    assert _safe_proposal(proposal, FACTS) is None
    assert _safe_proposal(SearchPreferencePatch(), FACTS) is None


def test_a_proposal_keeps_valid_fields_and_discards_invalid_ones() -> None:
    proposal = SearchPreferencePatch(
        included_roles=[" ML Engineer ", "ml engineer"],
        locations=["Cairo"],
        technologies=["Python"],
        industries=[],
        remote_scope=" Global ",
        seniority_levels=["senior", "mid"],
        reasoning="  Because the CV shows ranking work.  ",
        evidence_fact_ids=["f1", "unknown"],
        clarifying_questions=["  Which city? ", "   ", "Remote only?"],
    )
    result = _safe_proposal(proposal, FACTS)
    assert result is not None
    assert result["updates"] == {
        "included_roles": ["ML Engineer"],
        "locations": ["Cairo"],
        "technologies": ["Python"],
        "industries": [],
        "seniority_levels": ["SENIOR", "MID"],
        "remote_scope": "global",
    }
    assert result["reasoning"] == "Because the CV shows ranking work."
    assert result["evidence"] == [{"id": "f1", "title": "Built ranking", "category": "project"}]
    assert result["clarifyingQuestions"] == ["Which city?", "Remote only?"]


def test_one_unknown_seniority_voids_the_whole_seniority_list() -> None:
    proposal = SearchPreferencePatch(seniority_levels=["senior", "wizard"], locations=["Cairo"])
    result = _safe_proposal(proposal, FACTS)
    assert result is not None
    assert "seniority_levels" not in result["updates"]
    assert result["updates"]["locations"] == ["Cairo"]


def test_navigate_needs_a_page_and_other_actions_must_not_carry_one() -> None:
    assert _safe_command(AssistantCommand(action="navigate")) is None
    assert _safe_command(AssistantCommand(action="navigate", page="jobs")) == {
        "action": "navigate",
        "page": "jobs",
        "target_query": None,
        "instructions": None,
    }
    assert _safe_command(AssistantCommand(action="start_discovery", page="jobs")) is None
    assert _safe_command(None) is None


@pytest.mark.parametrize(
    "action",
    [
        "shortlist_job",
        "open_job",
        "mark_not_interested",
        "prepare_application",
        "auto_fill_application",
        "rate_resume",
        "tailor_resume",
    ],
)
def test_job_actions_need_a_named_target(action: str) -> None:
    assert _safe_command(AssistantCommand(action=action, target_query="   ")) is None  # type: ignore[arg-type]
    command = _safe_command(
        AssistantCommand(action=action, target_query=" Acme ML ", instructions=" brief ")  # type: ignore[arg-type]
    )
    assert command == {
        "action": action,
        "page": None,
        "target_query": "Acme ML",
        "instructions": "brief",
    }


def test_start_discovery_needs_no_target() -> None:
    assert _safe_command(AssistantCommand(action="start_discovery")) == {
        "action": "start_discovery",
        "page": None,
        "target_query": None,
        "instructions": None,
    }


def test_the_run_input_bounds_history_and_requires_a_message() -> None:
    body = {"threadId": "t", "runId": "r", "messages": [{"role": "user", "content": "hi"}]}
    parsed = AGUIRunInput.model_validate(body)
    assert parsed.thread_id == "t"
    assert parsed.messages[0].id
    with pytest.raises(ValidationError):
        AGUIRunInput.model_validate({**body, "messages": []})
    with pytest.raises(ValidationError):
        AGUIRunInput.model_validate({**body, "messages": [{"role": "system", "content": "x"}]})
    with pytest.raises(ValidationError):
        AGUIRunInput.model_validate({**body, "messages": [{"role": "user", "content": ""}]})
