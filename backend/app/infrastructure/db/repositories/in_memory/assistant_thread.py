"""In-memory store for assistant threads and messages (test double)."""

from __future__ import annotations

import uuid
from typing import Any, cast

from app.domain.assistant.thread import AssistantThread, ThreadMessage
from app.domain.ports import AssistantThreadRepository
from app.infrastructure.db.repositories.in_memory._base import (
    MemoryRepository,
    MemorySession,
)


class InMemoryAssistantThreadRepository(MemoryRepository, AssistantThreadRepository):
    """In-memory store for assistant threads and messages."""

    table = "assistant_threads"
    messages_table = "assistant_messages"

    def __init__(self, session: MemorySession) -> None:
        super().__init__(session)

    async def get_thread(self, thread_id: uuid.UUID) -> AssistantThread | None:
        row = await self._find(id=str(thread_id))
        if row is not None:
            return cast(AssistantThread, row["record"])
        for staged in self._session.pending.get(self.table, []):
            if staged.get("id") == str(thread_id):
                return cast(AssistantThread, staged["record"])
        return None

    async def list_threads(
        self, candidate_id: str, *, limit: int = 50, offset: int = 0
    ) -> list[AssistantThread]:
        threads: list[AssistantThread] = []
        for row in self._session.committed_rows(self.table):
            if row.get("candidate_id") == candidate_id:
                threads.append(cast(AssistantThread, row["record"]))
        for staged in self._session.pending.get(self.table, []):
            if staged.get("candidate_id") == candidate_id:
                threads.append(cast(AssistantThread, staged["record"]))
        threads.sort(key=lambda t: t.updated_at, reverse=True)
        return threads[offset : offset + limit]

    async def delete_all_for_candidate(self, candidate_id: str) -> int:
        rows = self._session.committed_rows(self.table)
        ids = {str(row["id"]) for row in rows if row.get("candidate_id") == candidate_id}
        for thread_id in ids:
            await self.delete_thread(thread_id)
        for store in (self._session.committed, self._session.pending):
            store[self.messages_table] = [
                row
                for row in store.get(self.messages_table, [])
                if str(row.get("thread_id")) not in ids
            ]
        return len(ids)

    async def create_thread(self, thread: AssistantThread) -> AssistantThread:
        self._session.stage(
            self.table,
            {
                "id": str(thread.id),
                "candidate_id": thread.candidate_id,
                "record": thread,
            },
        )
        return thread

    async def update_thread(self, thread: AssistantThread) -> AssistantThread:
        await self._replace(
            {"id": str(thread.id)},
            {"id": str(thread.id), "candidate_id": thread.candidate_id, "record": thread},
        )
        for i, staged in enumerate(self._session.pending.get(self.table, [])):
            if staged.get("id") == str(thread.id):
                self._session.pending[self.table][i] = {
                    "id": str(thread.id),
                    "candidate_id": thread.candidate_id,
                    "record": thread,
                }
        return thread

    async def delete_thread(self, thread_id: Any) -> bool:
        committed = self._session.committed.get(self.table, [])
        initial_len = len(committed)
        self._session.committed[self.table] = [
            r for r in committed if r.get("id") != str(thread_id)
        ]
        pending = self._session.pending.get(self.table, [])
        initial_pending = len(pending)
        self._session.pending[self.table] = [r for r in pending if r.get("id") != str(thread_id)]
        return (
            len(self._session.committed.get(self.table, [])) < initial_len
            or len(self._session.pending.get(self.table, [])) < initial_pending
        )

    async def add_message(self, message: ThreadMessage) -> ThreadMessage:
        self._session.stage(
            self.messages_table,
            {
                "id": str(message.id),
                "thread_id": str(message.thread_id),
                "record": message,
            },
        )
        return message

    async def save_message(self, message: ThreadMessage, *, candidate_id: str) -> ThreadMessage:
        thread = await self.get_thread(uuid.UUID(message.thread_id))
        if thread is None or thread.candidate_id != candidate_id:
            raise LookupError("Thread not found")
        for row in self._session.committed_rows(self.messages_table):
            if row.get("id") == message.id and row.get("thread_id") == message.thread_id:
                row["record"] = message
                return message
        raise LookupError("Message not found")

    async def list_messages(self, thread_id: uuid.UUID, *, limit: int = 100) -> list[ThreadMessage]:
        messages: list[ThreadMessage] = []
        for row in self._session.committed_rows(self.messages_table):
            if row.get("thread_id") == str(thread_id):
                messages.append(cast(ThreadMessage, row["record"]))
        for staged in self._session.pending.get(self.messages_table, []):
            if staged.get("thread_id") == str(thread_id):
                messages.append(cast(ThreadMessage, staged["record"]))
        messages.sort(key=lambda m: m.created_at)
        return messages[-limit:]
