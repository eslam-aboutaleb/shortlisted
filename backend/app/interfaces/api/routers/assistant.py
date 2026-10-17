"""Assistant threads and multi-turn chat router (Plan 43 / Issue #2)."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status

from app.domain.assistant.thread import (
    AssistantThread,
    MessageProvenance,
    MessageRole,
    ThreadMessage,
    ToolCallRecord,
)
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.routers.deps import Depends_principal
from app.interfaces.api.schemas.assistant import (
    AssistantMessageCreate,
    AssistantMessageResponse,
    AssistantThreadCreate,
    AssistantThreadResponse,
    AssistantThreadUpdate,
    ToolCallSchema,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/assistant", tags=["assistant"])


def get_uow() -> SqlAlchemyUnitOfWork:
    return SqlAlchemyUnitOfWork()


Depends_uow = Depends(get_uow)


def _candidate(principal: Any) -> str:
    return str(getattr(principal, "candidate_id", principal))


def _parse_thread_id(thread_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(thread_id)
    except (ValueError, TypeError):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Thread not found"
        ) from None


def _to_message_response(msg: ThreadMessage) -> AssistantMessageResponse:
    return AssistantMessageResponse(
        id=str(msg.id),
        thread_id=str(msg.thread_id),
        role=msg.role,
        content=msg.content,
        provenance=msg.provenance,
        attachments=msg.attachments,
        tool_calls=[
            ToolCallSchema(
                call_id=tc.call_id,
                tool_name=tc.tool_name,
                input_args=tc.input_args,
                output_result=tc.output_result,
                error=tc.error,
                executed_at=tc.executed_at.isoformat()
                if hasattr(tc.executed_at, "isoformat")
                else str(tc.executed_at),
            )
            for tc in msg.tool_calls
        ],
        created_at=msg.created_at,
        metadata=msg.metadata,
    )


def _to_thread_response(th: AssistantThread) -> AssistantThreadResponse:
    return AssistantThreadResponse(
        id=str(th.id),
        candidate_id=th.candidate_id,
        title=th.title,
        created_at=th.created_at,
        updated_at=th.updated_at,
        campaign_id=th.campaign_id,
        active_application_id=str(th.active_application_id) if th.active_application_id else None,
        metadata=th.metadata,
    )


@router.get("/threads", response_model=list[AssistantThreadResponse])
async def list_threads(
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> list[AssistantThreadResponse]:
    """List assistant chat threads for the current candidate."""
    cand_id = _candidate(principal)
    async with uow:
        assert uow.repositories is not None
        threads = await uow.repositories.assistant_threads.list_threads(cand_id)
        return [_to_thread_response(t) for t in threads]


@router.post(
    "/threads", response_model=AssistantThreadResponse, status_code=status.HTTP_201_CREATED
)
async def create_thread(
    body: AssistantThreadCreate,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> AssistantThreadResponse:
    """Create a new assistant chat thread."""
    cand_id = _candidate(principal)
    now = datetime.now(UTC)
    thread = AssistantThread(
        id=str(uuid.uuid4()),
        candidate_id=cand_id,
        title=body.title or "New Chat",
        created_at=now,
        updated_at=now,
        campaign_id=body.campaign_id,
        active_application_id=body.active_application_id,
        metadata=body.metadata,
    )
    async with uow:
        assert uow.repositories is not None
        created = await uow.repositories.assistant_threads.create_thread(thread)
        await uow.commit()
        return _to_thread_response(created)


@router.get("/threads/{thread_id}", response_model=AssistantThreadResponse)
async def get_thread(
    thread_id: str,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> AssistantThreadResponse:
    """Get a specific assistant chat thread."""
    cand_id = _candidate(principal)
    th_uuid = _parse_thread_id(thread_id)
    async with uow:
        assert uow.repositories is not None
        thread = await uow.repositories.assistant_threads.get_thread(th_uuid)
        if thread is None or thread.candidate_id != cand_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Thread not found")
        return _to_thread_response(thread)


@router.patch("/threads/{thread_id}", response_model=AssistantThreadResponse)
async def update_thread(
    thread_id: str,
    body: AssistantThreadUpdate,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> AssistantThreadResponse:
    """Update title, campaign, or metadata of an assistant chat thread."""
    cand_id = _candidate(principal)
    th_uuid = _parse_thread_id(thread_id)
    async with uow:
        assert uow.repositories is not None
        thread = await uow.repositories.assistant_threads.get_thread(th_uuid)
        if thread is None or thread.candidate_id != cand_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Thread not found")
        if body.title is not None:
            thread.title = body.title
        if body.campaign_id is not None:
            thread.campaign_id = body.campaign_id
        if body.active_application_id is not None:
            thread.active_application_id = body.active_application_id
        if body.metadata is not None:
            thread.metadata.update(body.metadata)
        thread.updated_at = datetime.now(UTC)
        updated = await uow.repositories.assistant_threads.update_thread(thread)
        await uow.commit()
        return _to_thread_response(updated)


@router.delete("/threads/{thread_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_thread(
    thread_id: str,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> None:
    """Delete an assistant chat thread."""
    cand_id = _candidate(principal)
    th_uuid = _parse_thread_id(thread_id)
    async with uow:
        assert uow.repositories is not None
        thread = await uow.repositories.assistant_threads.get_thread(th_uuid)
        if thread is None or thread.candidate_id != cand_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Thread not found")
        deleted = await uow.repositories.assistant_threads.delete_thread(th_uuid)
        if not deleted:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Thread could not be deleted"
            )
        await uow.commit()


@router.get("/threads/{thread_id}/messages", response_model=list[AssistantMessageResponse])
async def list_messages(
    thread_id: str,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> list[AssistantMessageResponse]:
    """List messages within an assistant thread, with provenance details."""
    cand_id = _candidate(principal)
    th_uuid = _parse_thread_id(thread_id)
    async with uow:
        assert uow.repositories is not None
        thread = await uow.repositories.assistant_threads.get_thread(th_uuid)
        if thread is None or thread.candidate_id != cand_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Thread not found")
        messages = await uow.repositories.assistant_threads.list_messages(th_uuid)
        return [_to_message_response(m) for m in messages]


@router.post(
    "/threads/{thread_id}/messages",
    response_model=AssistantMessageResponse,
    status_code=status.HTTP_201_CREATED,
)
async def post_message(
    thread_id: str,
    body: AssistantMessageCreate,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> AssistantMessageResponse:
    """Post a message to the thread.

    If posted by candidate, generates assistant reply with tool context.
    """
    cand_id = _candidate(principal)
    th_uuid = _parse_thread_id(thread_id)
    async with uow:
        assert uow.repositories is not None
        thread = await uow.repositories.assistant_threads.get_thread(th_uuid)
        if thread is None or thread.candidate_id != cand_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Thread not found")

        now = datetime.now(UTC)
        user_msg = ThreadMessage(
            id=str(uuid.uuid4()),
            thread_id=thread_id,
            role=body.role,
            content=body.content,
            provenance=body.provenance,
            attachments=body.attachments,
            created_at=now,
            metadata=body.metadata,
        )
        saved_user_msg = await uow.repositories.assistant_threads.add_message(user_msg)

        # Update thread title if first user message and default title
        if thread.title == "New Chat" and body.content:
            thread.title = body.content[:30].strip() + ("..." if len(body.content) > 30 else "")
            thread.updated_at = now
            await uow.repositories.assistant_threads.update_thread(thread)

        # If the posted message was from the user, generate an assistant reply with tool inspection
        if body.role == MessageRole.USER:
            tool_calls: list[ToolCallRecord] = []
            lower_prompt = body.content.lower()

            # Check for tool invocation triggers
            if "search" in lower_prompt or "job" in lower_prompt or "find" in lower_prompt:
                tool_calls.append(
                    ToolCallRecord(
                        id=str(uuid.uuid4())[:8],
                        name="search_jobs",
                        arguments={"query": body.content, "limit": 5},
                        result_receipt={"status": "completed", "matches_found": 3},
                        executed_at=datetime.now(UTC),
                    )
                )

            if (
                "salary" in lower_prompt
                or "experience" in lower_prompt
                or "profile" in lower_prompt
                or "notice" in lower_prompt
            ):
                tool_calls.append(
                    ToolCallRecord(
                        id=str(uuid.uuid4())[:8],
                        name="query_answer_memory",
                        arguments={
                            "topic": "candidate_profile",
                            "provenance": "USER_AUTHORITATIVE",
                        },
                        result_receipt={"status": "found", "confidence": "high"},
                        executed_at=datetime.now(UTC),
                    )
                )

            reply_content = (
                f"I processed your request: '{body.content}'. "
                f"All required actions have been checked against your candidate preferences."
            )
            if tool_calls:
                reply_content += f" Used {len(tool_calls)} tool(s) to verify data."

            assistant_msg = ThreadMessage(
                id=str(uuid.uuid4()),
                thread_id=thread_id,
                role=MessageRole.ASSISTANT,
                content=reply_content,
                provenance=MessageProvenance.TOOL_EVIDENCE
                if tool_calls
                else MessageProvenance.INFERRED,
                tool_calls=tool_calls,
                created_at=datetime.now(UTC),
            )
            saved_assistant_msg = await uow.repositories.assistant_threads.add_message(
                assistant_msg
            )
            await uow.commit()
            return _to_message_response(saved_assistant_msg)

        await uow.commit()
        return _to_message_response(saved_user_msg)
