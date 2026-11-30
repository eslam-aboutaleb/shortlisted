"""Durable operation identity, replay protection and the operation state machine.

Storage is a port: the SQL adapter must make `reserve` atomic on
`(principal, tool, idempotency_key)`. These rules are transport-neutral and are
verified here against an in-memory store; the SQL adapter is a separate step.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol

from app.application.capabilities.external import ErrorCode, ToolError

#: How long an idempotency key keeps returning its original operation.
DEFAULT_RETENTION = timedelta(hours=24)


class OperationState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    NEEDS_USER_ACTION = "needs_user_action"
    READY_FOR_REVIEW = "ready_for_review"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    UNCERTAIN = "uncertain"


TERMINAL = frozenset(
    {
        OperationState.SUCCEEDED,
        OperationState.FAILED,
        OperationState.CANCELLED,
        OperationState.UNCERTAIN,
    }
)
_ALLOWED: dict[OperationState, frozenset[OperationState]] = {
    OperationState.QUEUED: frozenset(
        {OperationState.RUNNING, OperationState.CANCELLED, OperationState.FAILED}
    ),
    OperationState.RUNNING: frozenset(
        {
            OperationState.NEEDS_USER_ACTION,
            OperationState.READY_FOR_REVIEW,
            OperationState.SUCCEEDED,
            OperationState.FAILED,
            OperationState.CANCELLED,
            OperationState.UNCERTAIN,
        }
    ),
    OperationState.NEEDS_USER_ACTION: frozenset(
        {OperationState.RUNNING, OperationState.CANCELLED, OperationState.FAILED}
    ),
    OperationState.READY_FOR_REVIEW: frozenset(
        {OperationState.SUCCEEDED, OperationState.CANCELLED, OperationState.FAILED}
    ),
    # Terminal states never change: a completed effect is not rewritten.
    **{state: frozenset() for state in TERMINAL},
}


@dataclass(frozen=True, slots=True)
class OperationRecord:
    id: str
    principal: str
    tool: str
    idempotency_key: str
    input_hash: str
    state: OperationState
    created_at: datetime
    updated_at: datetime
    expires_at: datetime
    cancel_requested: bool = False
    result: dict[str, Any] | None = None
    revision: int = 0
    arguments: dict[str, Any] = field(default_factory=dict, repr=False)
    lease_expires_at: datetime | None = None

    def view(self) -> dict[str, Any]:
        """Bounded, client-safe projection. Never includes the principal or input."""
        return {
            "operation_id": self.id,
            "tool": self.tool,
            "state": self.state.value,
            "terminal": self.state in TERMINAL,
            "cancel_requested": self.cancel_requested,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "result": self.result,
        }


#: The result keys that describe progress. The rest of a result (job lists, text
#: from postings) is left out of the activity feed.
_ACTIVITY_RESULT_KEYS = (
    "phase",
    "query",
    "round",
    "target",
    "seen",
    "qualifying_total",
    "matches_found",
    "sources_queried",
)


def activity_row(record: OperationRecord) -> dict[str, Any]:
    """One feed entry: what ran, its state and a few progress numbers."""
    result = record.result if isinstance(record.result, dict) else {}
    error = result.get("error")
    return {
        "operation_id": record.id,
        "tool": record.tool,
        "state": record.state.value,
        "terminal": record.state in TERMINAL,
        "created_at": record.created_at.isoformat(),
        "updated_at": record.updated_at.isoformat(),
        "progress": {
            key: result[key]
            for key in _ACTIVITY_RESULT_KEYS
            if isinstance(result.get(key), str | int | float)
        },
        "error_code": error.get("code") if isinstance(error, dict) else None,
    }


def can_renew(record: OperationRecord) -> bool:
    """Uncertain effects require reconciliation even beyond retention."""
    return record.state in TERMINAL and record.state is not OperationState.UNCERTAIN


class OperationStore(Protocol):
    async def reserve(self, record: OperationRecord, now: datetime) -> tuple[OperationRecord, bool]:
        """Atomically insert, or return the live record for (principal, tool, key).

        Returns `(record, created)`. An expired record for the same key is
        replaced only after a confirmed terminal outcome. Active and uncertain
        work keeps its identity until reconciled. Must be safe under concurrent callers.
        """
        ...

    async def get(self, principal: str, operation_id: str) -> OperationRecord | None: ...

    async def list_recent(self, principal: str, limit: int) -> list[OperationRecord]:
        """The principal's newest operations first, at most `limit`."""
        ...

    async def save(self, record: OperationRecord, *, expected_revision: int) -> bool:
        """Compare revisions, including cancellation writes; False if another writer won."""
        ...


def input_hash(tool: str, arguments: dict[str, Any]) -> str:
    canonical = json.dumps(
        {"tool": tool, "arguments": {k: v for k, v in arguments.items() if k != "_mcp_authority"}},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


class InMemoryOperationStore:
    """Reference store for tests. A lock stands in for the SQL unique constraint."""

    def __init__(self) -> None:
        self._by_key: dict[tuple[str, str, str], OperationRecord] = {}
        self._by_id: dict[str, OperationRecord] = {}
        self._lock = asyncio.Lock()

    async def reserve(self, record: OperationRecord, now: datetime) -> tuple[OperationRecord, bool]:
        key = (record.principal, record.tool, record.idempotency_key)
        async with self._lock:
            existing = self._by_key.get(key)
            if existing is not None and (existing.expires_at > now or not can_renew(existing)):
                return existing, False
            self._by_key[key] = record
            self._by_id[record.id] = record
            return record, True

    async def get(self, principal: str, operation_id: str) -> OperationRecord | None:
        record = self._by_id.get(operation_id)
        return record if record is not None and record.principal == principal else None

    async def list_recent(self, principal: str, limit: int) -> list[OperationRecord]:
        mine = [r for r in self._by_id.values() if r.principal == principal]
        return sorted(mine, key=lambda r: r.created_at, reverse=True)[:limit]

    async def save(self, record: OperationRecord, *, expected_revision: int) -> bool:
        async with self._lock:
            current = self._by_id.get(record.id)
            if current is None or current.revision != expected_revision:
                return False
            self._by_id[record.id] = record
            self._by_key[(record.principal, record.tool, record.idempotency_key)] = record
            return True


class OperationService:
    def __init__(
        self,
        store: OperationStore,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        retention: timedelta = DEFAULT_RETENTION,
    ) -> None:
        self._store, self._now, self._retention = store, now, retention

    async def start(
        self, principal: str, tool: str, idempotency_key: str, arguments: dict[str, Any]
    ) -> tuple[OperationRecord, bool]:
        """Reserve an operation. Returns `(record, replayed)`.

        Identical retries return the original record; the same key with a
        different payload is a conflict and never overwrites it.
        """
        if not idempotency_key or len(idempotency_key) > 128:
            raise ToolError(
                ErrorCode.INVALID_ARGUMENTS, "An idempotency key (1-128 chars) is required."
            )
        now = self._now()
        try:
            frozen_input = json.loads(json.dumps(arguments, allow_nan=False))
        except (ValueError, TypeError) as exc:
            raise ToolError(
                ErrorCode.INVALID_ARGUMENTS, "Arguments must be finite JSON values."
            ) from exc
        digest = input_hash(tool, frozen_input)
        candidate = OperationRecord(
            id=f"op_{uuid.uuid4().hex}",
            principal=principal,
            tool=tool,
            idempotency_key=idempotency_key,
            input_hash=digest,
            state=OperationState.QUEUED,
            created_at=now,
            updated_at=now,
            expires_at=now + self._retention,
            arguments=frozen_input,
        )
        record, created = await self._store.reserve(candidate, now)
        if not created and record.input_hash != digest:
            raise ToolError(
                ErrorCode.CONFLICT, "This idempotency key was already used with different input."
            )
        return record, not created

    async def recent(self, principal: str, limit: int = 30) -> list[dict[str, Any]]:
        """Client-safe activity rows, newest first: no input, no result bodies."""
        records = await self._store.list_recent(principal, max(1, min(limit, 100)))
        return [activity_row(record) for record in records]

    async def get(self, principal: str, operation_id: str) -> OperationRecord:
        record = await self._store.get(principal, operation_id)
        if record is None:  # another principal's id is indistinguishable from a missing one
            raise ToolError(ErrorCode.NOT_FOUND, "No such operation.")
        return record

    async def transition(
        self,
        principal: str,
        operation_id: str,
        new_state: OperationState,
        *,
        result: dict[str, Any] | None = None,
    ) -> OperationRecord:
        record = await self.get(principal, operation_id)
        if new_state not in _ALLOWED[record.state]:
            raise ToolError(
                ErrorCode.CONFLICT, f"Cannot move an operation from {record.state} to {new_state}."
            )
        updated = replace(
            record,
            state=new_state,
            revision=record.revision + 1,
            updated_at=self._now(),
            result=result if result is not None else record.result,
        )
        if not await self._store.save(updated, expected_revision=record.revision):
            raise ToolError(ErrorCode.CONFLICT, "The operation changed concurrently; retry.")
        return updated

    async def cancel(self, principal: str, operation_id: str) -> dict[str, Any]:
        """Cooperative cancellation. Reports whether work has actually stopped.

        A queued operation stops immediately. A running one only records the
        request: the worker must observe it, so `stopped` stays False. A finished
        operation is returned unchanged; completed side effects are not undone.
        """
        for _ in range(5):
            record = await self.get(principal, operation_id)
            if record.state in TERMINAL:
                return {
                    **record.view(),
                    "stopped": record.state is not OperationState.UNCERTAIN,
                    "note": "Outcome requires reconciliation; no replay is authorized."
                    if record.state is OperationState.UNCERTAIN
                    else "Already finished; nothing undone.",
                }
            queued = record.state is OperationState.QUEUED or (
                record.state in {OperationState.READY_FOR_REVIEW, OperationState.NEEDS_USER_ACTION}
                and record.result is not None
                and record.result.get("opened_browser") is False
            )
            flagged = replace(
                record,
                state=OperationState.CANCELLED if queued else record.state,
                cancel_requested=True,
                updated_at=self._now(),
                revision=record.revision + 1,
            )
            if await self._store.save(flagged, expected_revision=record.revision):
                return {
                    **flagged.view(),
                    "stopped": queued,
                    "note": "Stopped; saved results are retained."
                    if queued
                    else "Cancellation requested.",
                }
        raise ToolError(ErrorCode.CONFLICT, "The operation changed concurrently; retry.")
