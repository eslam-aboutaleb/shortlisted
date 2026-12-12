"""Assistant threads and multi-turn chat router (Plan 43 / Issue #2)."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from app.domain.assistant.thread import (
    AssistantThread,
    MessageProvenance,
    MessageRole,
    ThreadMessage,
    ToolCallRecord,
)
from app.domain.capabilities import ExecutionContext
from app.domain.connections.capability import ServiceType
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.provider_registry import provider_availability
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
                status=tc.status,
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


@router.get("/capabilities")
async def list_capabilities(
    request: Request, principal: Any = Depends_principal
) -> list[dict[str, Any]]:
    from app.application.assistant.runtime import TOOLS

    availability = provider_availability(
        request, _candidate(principal), request.app.dependency_overrides.get(get_uow, get_uow)
    )
    inventory = []
    for name, description in TOOLS.items():
        decision = await availability.for_tool(name)
        inventory.append(
            {
                "name": name,
                "description": description,
                "state": "available" if decision.authorized else "unavailable",
                "reason": decision.reason,
            }
        )
    return [
        *inventory,
        {
            "name": "submit_application",
            "description": "Review, approve, and submit using the application review flow.",
            "state": "secure_handoff",
            "handoff": "/applications",
        },
        {
            "name": "source_administration",
            "description": "Source and compliance changes require server administration.",
            "state": "unavailable",
            "reason": "NOT_SUPPORTED",
        },
        {
            "name": "voice",
            "description": "Voice input has no configured adapter.",
            "state": "unavailable",
        },
    ]


@router.get("/threads", response_model=list[AssistantThreadResponse])
async def list_threads(
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> list[AssistantThreadResponse]:
    """List assistant chat threads for the current candidate."""
    cand_id = _candidate(principal)
    async with uow:
        assert uow.repositories is not None
        threads = await uow.repositories.assistant_threads.list_threads(
            cand_id, limit=limit, offset=offset
        )
        return [_to_thread_response(t) for t in threads]


@router.delete("/threads")
async def delete_all_history(
    confirm: bool = Query(default=False),
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> dict[str, Any]:
    from app.application.assistant.history import delete_history

    if not confirm:
        raise HTTPException(status_code=422, detail="Confirm account-wide conversation deletion.")
    async with uow:
        assert uow.repositories is not None
        count = await delete_history(uow.repositories.assistant_threads, _candidate(principal))
        await uow.commit()
    return {"deleted_count": count, "failed_ids": []}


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
async def post_message(  # noqa: PLR0915
    thread_id: str,
    body: AssistantMessageCreate,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> AssistantMessageResponse:
    """Post a message to the thread.

    If posted by candidate, generates assistant reply with tool context.
    """
    if body.role != MessageRole.USER or body.provenance != MessageProvenance.USER_AUTHORITATIVE:
        raise HTTPException(
            status_code=422, detail="Only candidate-authored user messages are accepted"
        )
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
        await uow.repositories.assistant_threads.add_message(user_msg)

        # Update thread title if first user message and default title
        if thread.title == "New Chat" and body.content:
            thread.title = body.content[:30].strip() + ("..." if len(body.content) > 30 else "")
            thread.updated_at = now
            await uow.repositories.assistant_threads.update_thread(thread)

        history = await uow.repositories.assistant_threads.list_messages(th_uuid)
        await uow.commit()

    from app.application.assistant.runtime import run_turn
    from app.interfaces.api.routers.assistant_tools import AssistantTools

    tools = AssistantTools(
        request, principal, request.app.dependency_overrides.get(get_uow, get_uow)
    )
    assistant_msg = ThreadMessage.create_assistant(
        thread_id,
        "Processing the request. Recorded activity is available below.",
        metadata={"status": "running", "user_message_id": user_msg.id},
    )
    async with uow:
        assert uow.repositories is not None
        await uow.repositories.assistant_threads.add_message(assistant_msg)
        await uow.commit()

    async def persist_receipt(receipt: ToolCallRecord) -> None:
        assistant_msg.tool_calls.append(receipt)
        assistant_msg.provenance = MessageProvenance.TOOL_EVIDENCE
        async with uow:
            assert uow.repositories is not None
            await uow.repositories.assistant_threads.save_message(
                assistant_msg, candidate_id=cand_id
            )
            await uow.commit()

    async def model_enabled() -> bool:
        async with uow:
            assert uow.repositories is not None
            connection = await uow.repositories.tool_connections.get(
                ServiceType.MODELS, candidate_id=cand_id
            )
            return connection is None or connection.enabled

    try:
        content, receipts = await run_turn(
            llm=getattr(request.app.state, "llm", None),
            history=history,
            execute=tools.execute,
            context=ExecutionContext(candidate_id=cand_id),
            persist_receipt=persist_receipt,
            can_continue=model_enabled,
            model_timeout_seconds=(
                request.app.state.settings.llm.request_timeout_seconds
                if getattr(getattr(request.app.state, "settings", None), "llm", None)
                and request.app.state.settings.llm.gateway_mode == "codex"
                else 30
            ),
            is_available=provider_availability(
                request, cand_id, request.app.dependency_overrides.get(get_uow, get_uow)
            ).can_use_tool,
        )
    except Exception as exc:
        logger.error("Assistant turn failed (%s)", type(exc).__name__)
        content, receipts = (
            "AI assistance failed. Inspect the application ledger before retrying an action.",
            assistant_msg.tool_calls,
        )
    assistant_msg.content = content
    assistant_msg.tool_calls = receipts
    assistant_msg.metadata = {"status": "finished", "user_message_id": user_msg.id}
    assistant_msg.provenance = (
        MessageProvenance.TOOL_EVIDENCE if receipts else MessageProvenance.INFERRED
    )
    async with uow:
        assert uow.repositories is not None
        current = await uow.repositories.assistant_threads.get_thread(th_uuid)
        if current is None or current.candidate_id != cand_id:
            raise HTTPException(status_code=404, detail="Thread not found")
        current.updated_at = datetime.now(UTC)
        await uow.repositories.assistant_threads.update_thread(current)
        result = await uow.repositories.assistant_threads.save_message(
            assistant_msg, candidate_id=cand_id
        )
        await uow.commit()
        return _to_message_response(result)
