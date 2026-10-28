"""SQL store for assistant threads and messages (Plan 43 / Issue #2)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, cast

from sqlalchemy import delete, desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.assistant.thread import (
    AssistantThread,
    MessageProvenance,
    MessageRole,
    ThreadMessage,
    ToolCallRecord,
)
from app.domain.ports import AssistantThreadRepository
from app.infrastructure.db.models import (
    AssistantMessage as AssistantMessageModel,
)
from app.infrastructure.db.models import (
    AssistantThread as AssistantThreadModel,
)


def _to_uuid(val: Any) -> uuid.UUID:
    if isinstance(val, uuid.UUID):
        return val
    return uuid.UUID(str(val))


def _thread_to_domain(model: AssistantThreadModel) -> AssistantThread:
    return AssistantThread(
        id=str(model.id),
        candidate_id=model.candidate_id,
        title=model.title,
        created_at=cast(datetime, model.created_at),
        updated_at=cast(datetime, model.updated_at),
        campaign_id=model.campaign_id,
        active_application_id=str(model.active_application_id)
        if model.active_application_id
        else None,
        metadata=dict(model.metadata_json or {}),
    )


def _thread_to_model(domain: AssistantThread) -> AssistantThreadModel:
    app_id = _to_uuid(domain.active_application_id) if domain.active_application_id else None
    return AssistantThreadModel(
        id=_to_uuid(domain.id),
        candidate_id=domain.candidate_id,
        title=domain.title,
        campaign_id=domain.campaign_id,
        active_application_id=app_id,
        metadata_json=dict(domain.metadata or {}),
        created_at=domain.created_at,
        updated_at=domain.updated_at,
    )


def _message_to_domain(model: AssistantMessageModel) -> ThreadMessage:
    raw_tool_calls = model.tool_calls or []
    tool_calls: list[ToolCallRecord] = []
    for tc in raw_tool_calls:
        if isinstance(tc, dict):
            tool_calls.append(
                ToolCallRecord(
                    id=tc.get("id") or tc.get("call_id", ""),
                    name=tc.get("name") or tc.get("tool_name", ""),
                    arguments=tc.get("arguments") or tc.get("input_args", {}),
                    result_receipt=tc.get("result_receipt") or tc.get("output_result"),
                    error_detail=tc.get("error_detail") or tc.get("error"),
                    status=tc.get("status", "COMPLETED"),
                    executed_at=datetime.fromisoformat(tc["executed_at"])
                    if tc.get("executed_at")
                    else cast(datetime, model.created_at),
                )
            )
    return ThreadMessage(
        id=str(model.id),
        thread_id=str(model.thread_id),
        role=MessageRole(model.role),
        content=model.content,
        provenance=(MessageProvenance(model.provenance)),
        attachments=list(model.attachments or []),
        tool_calls=tool_calls,
        created_at=cast(datetime, model.created_at),
        metadata=dict(model.metadata_json or {}),
    )


def _message_to_model(domain: ThreadMessage) -> AssistantMessageModel:
    tc_data = [
        {
            "id": tc.id,
            "call_id": tc.call_id,
            "name": tc.name,
            "tool_name": tc.tool_name,
            "arguments": tc.arguments,
            "input_args": tc.input_args,
            "result_receipt": tc.result_receipt,
            "output_result": tc.output_result,
            "error_detail": tc.error_detail,
            "status": tc.status,
            "error": tc.error,
            "executed_at": tc.executed_at.isoformat()
            if hasattr(tc.executed_at, "isoformat")
            else str(tc.executed_at),
        }
        for tc in domain.tool_calls
    ]
    return AssistantMessageModel(
        id=_to_uuid(domain.id),
        thread_id=_to_uuid(domain.thread_id),
        role=domain.role.value if hasattr(domain.role, "value") else str(domain.role),
        content=domain.content,
        provenance=(
            domain.provenance.value
            if hasattr(domain.provenance, "value")
            else str(domain.provenance)
        ),
        attachments=list(domain.attachments or []),
        tool_calls=tc_data,
        metadata_json=dict(domain.metadata or {}),
        created_at=domain.created_at,
    )


class SqlAssistantThreadRepository(AssistantThreadRepository):
    """Postgres-backed store for assistant threads and messages."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_thread(self, thread_id: uuid.UUID) -> AssistantThread | None:
        stmt = select(AssistantThreadModel).where(AssistantThreadModel.id == thread_id)
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return _thread_to_domain(row) if row is not None else None

    async def list_threads(
        self, candidate_id: str, *, limit: int = 50, offset: int = 0
    ) -> list[AssistantThread]:
        stmt = (
            select(AssistantThreadModel)
            .where(AssistantThreadModel.candidate_id == candidate_id)
            .order_by(desc(AssistantThreadModel.updated_at))
            .limit(limit)
            .offset(offset)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [_thread_to_domain(r) for r in rows]

    async def create_thread(self, thread: AssistantThread) -> AssistantThread:
        model = _thread_to_model(thread)
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return _thread_to_domain(model)

    async def delete_all_for_candidate(self, candidate_id: str) -> int:
        owned = select(AssistantThreadModel.id).where(
            AssistantThreadModel.candidate_id == candidate_id
        )
        await self._session.execute(
            delete(AssistantMessageModel).where(AssistantMessageModel.thread_id.in_(owned))
        )
        deleted = await self._session.scalars(
            delete(AssistantThreadModel)
            .where(AssistantThreadModel.candidate_id == candidate_id)
            .returning(AssistantThreadModel.id)
        )
        return len(deleted.all())

    async def update_thread(self, thread: AssistantThread) -> AssistantThread:
        th_uuid = _to_uuid(thread.id)
        stmt = select(AssistantThreadModel).where(AssistantThreadModel.id == th_uuid)
        model = (await self._session.execute(stmt)).scalar_one_or_none()
        if model is None:
            return await self.create_thread(thread)
        model.title = thread.title
        model.campaign_id = thread.campaign_id
        model.active_application_id = (
            _to_uuid(thread.active_application_id) if thread.active_application_id else None
        )
        model.metadata_json = dict(thread.metadata or {})
        model.updated_at = thread.updated_at
        await self._session.flush()
        await self._session.refresh(model)
        return _thread_to_domain(model)

    async def delete_thread(self, thread_id: uuid.UUID) -> bool:
        stmt = select(AssistantThreadModel).where(AssistantThreadModel.id == thread_id)
        model = (await self._session.execute(stmt)).scalar_one_or_none()
        if model is None:
            return False
        await self._session.delete(model)
        await self._session.flush()
        return True

    async def add_message(self, message: ThreadMessage) -> ThreadMessage:
        model = _message_to_model(message)
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return _message_to_domain(model)

    async def save_message(self, message: ThreadMessage, *, candidate_id: str) -> ThreadMessage:
        stmt = (
            select(AssistantMessageModel)
            .join(
                AssistantThreadModel,
                AssistantThreadModel.id == AssistantMessageModel.thread_id,
            )
            .where(
                AssistantMessageModel.id == _to_uuid(message.id),
                AssistantMessageModel.thread_id == _to_uuid(message.thread_id),
                AssistantThreadModel.candidate_id == candidate_id,
            )
        )
        model = (await self._session.execute(stmt)).scalar_one()
        replacement = _message_to_model(message)
        model.content = replacement.content
        model.tool_calls = replacement.tool_calls
        model.metadata_json = replacement.metadata_json
        model.provenance = replacement.provenance
        await self._session.flush()
        return _message_to_domain(model)

    async def list_messages(self, thread_id: uuid.UUID, *, limit: int = 100) -> list[ThreadMessage]:
        stmt = (
            select(AssistantMessageModel)
            .where(AssistantMessageModel.thread_id == thread_id)
            .order_by(AssistantMessageModel.created_at.desc(), AssistantMessageModel.id.desc())
            .limit(limit)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [_message_to_domain(r) for r in reversed(rows)]
