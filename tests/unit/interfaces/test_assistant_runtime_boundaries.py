"""Model turns cannot bypass schemas, budgets, or persisted receipt boundaries."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.application.assistant.runtime import run_turn
from app.domain.assistant.thread import ThreadMessage, ToolCallRecord

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "step",
    [
        {"tool": "forged_submit", "arguments_json": "{}"},
        {"tool": "search_jobs", "arguments_json": "not-json"},
        {"tool": "search_jobs", "arguments_json": "[]"},
    ],
)
async def test_unsupported_or_malformed_calls_do_not_execute(step):
    execute = AsyncMock()
    model = SimpleNamespace(
        complete_structured=AsyncMock(return_value=SimpleNamespace(parsed=step))
    )
    text, receipts = await run_turn(llm=model, history=[], execute=execute)
    assert text and receipts == []
    execute.assert_not_awaited()


async def test_argument_schema_refuses_model_generated_authority_and_retains_prior_observations():
    execute = AsyncMock(return_value={"status": "found"})
    model = SimpleNamespace(
        complete_structured=AsyncMock(
            side_effect=[
                SimpleNamespace(
                    parsed={
                        "tool": "prepare_application",
                        "arguments_json": '{"job_id":"owned","approved":true}',
                    }
                ),
                SimpleNamespace(parsed={"tool": "finish"}),
            ]
        )
    )
    history = [
        ThreadMessage.create_assistant(
            "thread",
            "Recorded",
            tool_calls=[
                ToolCallRecord(
                    id="previous", name="search_jobs", result_receipt={"jobs": []}
                )
            ],
        )
    ]
    _, receipts = await run_turn(llm=model, history=history, execute=execute)
    execute.assert_not_awaited()
    assert receipts[0].status == "FAILED"
    assert receipts[0].error == "ValueError"
    assert (
        "Persisted tool observations"
        in model.complete_structured.await_args_list[0].args[0].messages[-1].content
    )


async def test_action_budget_stops_new_work_after_retaining_real_results():
    execute = AsyncMock(return_value={"status": "completed", "matches_found": 0})
    model = SimpleNamespace(
        complete_structured=AsyncMock(
            return_value=SimpleNamespace(
                parsed={"tool": "search_jobs", "arguments_json": '{"query":"Python"}'}
            )
        )
    )
    persisted = AsyncMock()
    text, receipts = await run_turn(
        llm=model, history=[], execute=execute, max_steps=2, persist_receipt=persisted
    )
    assert execute.await_count == persisted.await_count == len(receipts) == 2
    assert "action limit" in text
    assert "not continued in the background" in text
    assert len({receipt.id for receipt in receipts}) == 2


async def test_unresponsive_model_stops_at_deadline_without_claiming_tool_execution():
    import asyncio

    async def blocked(*args, **kwargs):
        await asyncio.Event().wait()

    model = SimpleNamespace(complete_structured=blocked)
    execute = AsyncMock()
    text, receipts = await run_turn(
        llm=model, history=[], execute=execute, model_timeout_seconds=0.01
    )
    assert receipts == [] and "provider failed" in text
    execute.assert_not_awaited()


async def test_disconnect_while_model_is_in_flight_prevents_its_next_tool_call():
    execute = AsyncMock()
    model = SimpleNamespace(
        complete_structured=AsyncMock(
            return_value=SimpleNamespace(
                parsed={"tool": "search_jobs", "arguments_json": '{"query":"Python"}'}
            )
        )
    )
    enabled = AsyncMock(side_effect=[True, False])
    text, receipts = await run_turn(
        llm=model, history=[], execute=execute, can_continue=enabled
    )
    execute.assert_not_awaited()
    assert "disconnected before" in text and receipts == []


async def test_model_sees_only_current_tools_and_revocation_before_dispatch_is_blocked():
    available = {"list_jobs", "get_search_preferences"}
    execute = AsyncMock()
    schemas = []

    async def allowed(name):
        return name in available

    async def model_call(request, schema):
        schemas.append(schema)
        assert "search_jobs" not in request.messages[0].content
        available.remove("list_jobs")
        return SimpleNamespace(parsed={"tool": "list_jobs", "arguments_json": "{}"})

    model = SimpleNamespace(complete_structured=AsyncMock(side_effect=model_call))
    _, receipts = await run_turn(
        llm=model, history=[], execute=execute, is_available=allowed, max_steps=1
    )
    assert schemas[0]["properties"]["tool"]["enum"] == [
        "finish",
        "list_jobs",
        "get_search_preferences",
    ]
    assert len(receipts) == 1 and receipts[0].status == "BLOCKED"
    execute.assert_not_awaited()
