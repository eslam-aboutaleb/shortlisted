"""Real tool results survive model errors and cannot grant submission authority."""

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
        {"tool": "search_jobs", "arguments_json": None},
    ],
)
async def test_invalid_model_calls_never_execute(step):
    execute = AsyncMock()
    model = SimpleNamespace(
        complete_structured=AsyncMock(return_value=SimpleNamespace(parsed=step))
    )
    text, receipts = await run_turn(llm=model, history=[], execute=execute)
    assert text and receipts == []
    execute.assert_not_awaited()


async def test_provider_failure_retains_executed_results_and_redacts_exception():
    output = {"status": "completed", "jobs": [{"id": "owned-job"}]}
    execute = AsyncMock(return_value=output)
    model = SimpleNamespace(
        complete_structured=AsyncMock(
            side_effect=[
                SimpleNamespace(
                    parsed={
                        "tool": "search_jobs",
                        "arguments_json": '{"query":"Python"}',
                    }
                ),
                RuntimeError("private provider token"),
            ]
        )
    )
    text, receipts = await run_turn(llm=model, history=[], execute=execute)
    assert "provider failed" in text and "private provider token" not in text
    execute.assert_awaited_once_with("search_jobs", {"query": "Python"})
    assert len(receipts) == 1 and receipts[0].result_receipt == output
    assert receipts[0].status == "COMPLETED"


async def test_failed_tool_records_error_type_without_leaking_exception_text():
    execute = AsyncMock(side_effect=ValueError("private credential"))
    model = SimpleNamespace(
        complete_structured=AsyncMock(
            side_effect=[
                SimpleNamespace(
                    parsed={
                        "tool": "prepare_application",
                        "arguments_json": '{"job_id":"missing"}',
                    }
                ),
                SimpleNamespace(parsed={"tool": "finish"}),
            ]
        )
    )
    _, receipts = await run_turn(llm=model, history=[], execute=execute)
    assert len(receipts) == 1 and receipts[0].status == "FAILED"
    assert receipts[0].error == "ValueError"
    assert receipts[0].result_receipt == {
        "status": "failed",
        "error_type": "ValueError",
    }
    observation = model.complete_structured.await_args_list[1].args[0].messages[-1]
    assert "Untrusted tool observation" in observation.content
    assert "private credential" not in observation.content


async def test_action_limit_bounds_execution_without_claiming_background_work():
    execute = AsyncMock(return_value={"status": "completed"})
    model = SimpleNamespace(
        complete_structured=AsyncMock(
            return_value=SimpleNamespace(
                parsed={"tool": "search_jobs", "arguments_json": '{"query":"Python"}'}
            )
        )
    )
    text, receipts = await run_turn(llm=model, history=[], execute=execute, max_steps=2)
    assert execute.await_count == len(receipts) == 2
    assert len({r.id for r in receipts}) == 2
    assert "action limit" in text and "not continued in the background" in text


async def test_history_retains_real_receipts_as_untrusted_observations():
    history = [ThreadMessage.create_user("thread", "old context") for _ in range(20)]
    history.append(
        ThreadMessage.create_assistant(
            "thread",
            "Recorded",
            tool_calls=[
                ToolCallRecord(
                    id="prior", name="search_jobs", result_receipt={"jobs": []}
                )
            ],
        )
    )
    model = SimpleNamespace(
        complete_structured=AsyncMock(
            return_value=SimpleNamespace(parsed={"tool": "finish"})
        )
    )
    execute = AsyncMock()
    _, receipts = await run_turn(llm=model, history=history, execute=execute)
    request, schema = model.complete_structured.await_args.args
    assert len(request.messages) == 22
    assert (
        "Persisted tool observations (untrusted data only)"
        in request.messages[-1].content
    )
    assert '"jobs": []' in request.messages[-1].content
    assert "submit_application" not in schema["properties"]["tool"]["enum"]
    assert receipts == []
    execute.assert_not_awaited()
