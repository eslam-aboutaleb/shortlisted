"""Assistant thread and message domain models (Issue #2 / Plan 43).

Persists server-side threads, message provenance, tool call receipts,
and campaign links.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import uuid4


class MessageRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"
    SYSTEM = "system"
    TOOL = "tool"


class MessageProvenance(StrEnum):
    """Authority of the message content."""

    USER_AUTHORITATIVE = "USER_AUTHORITATIVE"
    TOOL_EVIDENCE = "TOOL_EVIDENCE"
    DOCUMENT_EVIDENCE = "DOCUMENT_EVIDENCE"
    INFERRED = "INFERRED"


@dataclass(slots=True)
class ToolCallRecord:
    """A bounded tool execution receipt recorded in thread context."""

    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    result_receipt: dict[str, Any] | None = None
    status: str = "COMPLETED"  # COMPLETED | FAILED | BLOCKED
    error_detail: str | None = None
    executed_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    @property
    def call_id(self) -> str:
        return self.id

    @property
    def tool_name(self) -> str:
        return self.name

    @property
    def input_args(self) -> dict[str, Any]:
        return self.arguments

    @property
    def output_result(self) -> Any:
        return self.result_receipt

    @property
    def error(self) -> str | None:
        return self.error_detail


@dataclass(slots=True)
class ThreadMessage:
    """One immutable message inside an assistant thread."""

    id: str
    thread_id: str
    role: MessageRole
    content: str
    provenance: MessageProvenance = MessageProvenance.USER_AUTHORITATIVE
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    attachments: list[dict[str, Any]] = field(default_factory=list)
    proposal: dict[str, Any] | None = None
    command: dict[str, Any] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    @classmethod
    def create_user(
        cls,
        thread_id: str,
        content: str,
        *,
        message_id: str | None = None,
        provenance: MessageProvenance = MessageProvenance.USER_AUTHORITATIVE,
        attachments: list[dict[str, Any]] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> ThreadMessage:
        return cls(
            id=message_id or str(uuid4()),
            thread_id=thread_id,
            role=MessageRole.USER,
            content=content.strip(),
            provenance=provenance,
            attachments=attachments or [],
            metadata=metadata or {},
        )

    @classmethod
    def create_assistant(
        cls,
        thread_id: str,
        content: str,
        *,
        tool_calls: list[ToolCallRecord] | None = None,
        proposal: dict[str, Any] | None = None,
        command: dict[str, Any] | None = None,
        message_id: str | None = None,
        provenance: MessageProvenance = MessageProvenance.INFERRED,
        metadata: dict[str, Any] | None = None,
    ) -> ThreadMessage:
        return cls(
            id=message_id or str(uuid4()),
            thread_id=thread_id,
            role=MessageRole.ASSISTANT,
            content=content.strip(),
            provenance=provenance,
            tool_calls=tool_calls or [],
            proposal=proposal,
            command=command,
            metadata=metadata or {},
        )


@dataclass(slots=True)
class AssistantThread:
    """A server-persisted conversation thread associated with a candidate."""

    id: str
    candidate_id: str
    title: str
    campaign_id: str | None = None
    active_application_id: str | None = None
    messages: list[ThreadMessage] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    @classmethod
    def create(
        cls,
        candidate_id: str,
        *,
        title: str = "New conversation",
        campaign_id: str | None = None,
        active_application_id: str | None = None,
        thread_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AssistantThread:
        now = datetime.now(UTC)
        return cls(
            id=thread_id or str(uuid4()),
            candidate_id=candidate_id,
            title=title.strip() or "New conversation",
            campaign_id=campaign_id,
            active_application_id=active_application_id,
            messages=[],
            metadata=metadata or {},
            created_at=now,
            updated_at=now,
        )

    def add_message(self, message: ThreadMessage) -> None:
        self.messages.append(message)
        self.updated_at = datetime.now(UTC)

    def link_campaign(self, campaign_id: str) -> None:
        self.campaign_id = campaign_id
        self.updated_at = datetime.now(UTC)

    def update_title(self, new_title: str) -> None:
        if new_title.strip():
            self.title = new_title.strip()
            self.updated_at = datetime.now(UTC)
