"""Unit tests for assistant thread and message domain models."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from app.domain.assistant.thread import (
    AssistantThread,
    MessageProvenance,
    MessageRole,
    ThreadMessage,
    ToolCallRecord,
)


def test_create_thread_and_messages() -> None:
    now = datetime.now(UTC)
    th_id = str(uuid.uuid4())
    thread = AssistantThread(
        id=th_id,
        candidate_id="cand_123",
        title="Job Search Assistance",
        created_at=now,
        updated_at=now,
    )
    assert thread.title == "Job Search Assistance"
    assert thread.candidate_id == "cand_123"

    user_msg = ThreadMessage(
        id=str(uuid.uuid4()),
        thread_id=th_id,
        role=MessageRole.USER,
        content="Find remote Staff Engineer roles in the EU",
        provenance=MessageProvenance.USER_AUTHORITATIVE,
        created_at=now,
    )
    assert user_msg.role == MessageRole.USER
    assert user_msg.provenance == MessageProvenance.USER_AUTHORITATIVE
    assert user_msg.tool_calls == []

    tool_call = ToolCallRecord(
        id="call_abc123",
        name="search_jobs",
        arguments={"title": "Staff Engineer", "location": "EU", "remote": True},
        result_receipt={"count": 5},
    )
    assistant_msg = ThreadMessage(
        id=str(uuid.uuid4()),
        thread_id=th_id,
        role=MessageRole.ASSISTANT,
        content="I found 5 relevant roles matching your seniority and location preferences.",
        provenance=MessageProvenance.TOOL_EVIDENCE,
        tool_calls=[tool_call],
        created_at=now,
    )
    assert assistant_msg.role == MessageRole.ASSISTANT
    assert assistant_msg.provenance == MessageProvenance.TOOL_EVIDENCE
    assert len(assistant_msg.tool_calls) == 1
    assert assistant_msg.tool_calls[0].tool_name == "search_jobs"
