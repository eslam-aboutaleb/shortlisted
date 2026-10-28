"""Schemas for Assistant Threads & Messages (Plan 43 / Issue #2)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.domain.assistant.thread import MessageProvenance, MessageRole


class ToolCallSchema(BaseModel):
    status: str = "COMPLETED"
    call_id: str
    tool_name: str
    input_args: dict[str, Any] = Field(default_factory=dict)
    output_result: Any | None = None
    error: str | None = None
    executed_at: str | None = None


class AssistantMessageCreate(BaseModel):
    content: str
    role: MessageRole = MessageRole.USER
    provenance: MessageProvenance = MessageProvenance.USER_AUTHORITATIVE
    attachments: list[dict[str, Any]] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("role", mode="before")
    @classmethod
    def normalize_role(cls, v: Any) -> Any:
        if isinstance(v, str):
            v_clean = v.lower().strip()
            return MessageRole(v_clean) if v_clean in MessageRole._value2member_map_ else v
        return v

    @field_validator("provenance", mode="before")
    @classmethod
    def normalize_provenance(cls, v: Any) -> Any:
        if isinstance(v, str):
            v_clean = v.upper().strip()
            if v_clean in MessageProvenance._value2member_map_:
                return MessageProvenance(v_clean)
            return v
        return v


class AssistantMessageResponse(BaseModel):
    id: str
    thread_id: str
    role: MessageRole
    content: str
    provenance: MessageProvenance
    attachments: list[dict[str, Any]] = Field(default_factory=list)
    tool_calls: list[ToolCallSchema] = Field(default_factory=list)
    created_at: datetime
    metadata: dict[str, Any] = Field(default_factory=dict)


class AssistantThreadCreate(BaseModel):
    title: str = "New Chat"
    campaign_id: str | None = None
    active_application_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class AssistantThreadUpdate(BaseModel):
    title: str | None = None
    campaign_id: str | None = None
    active_application_id: str | None = None
    metadata: dict[str, Any] | None = None


class AssistantThreadResponse(BaseModel):
    id: str
    candidate_id: str
    title: str
    created_at: datetime
    updated_at: datetime
    campaign_id: str | None = None
    active_application_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
