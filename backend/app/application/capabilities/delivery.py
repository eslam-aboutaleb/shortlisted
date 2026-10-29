"""Recoverable delivery of accepted commands; transport lifetime owns no work."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from time import monotonic
from typing import Any, Protocol

from app.application.capabilities.external import ErrorCode, ToolError
from app.application.capabilities.operations import (
    OperationRecord,
    OperationService,
    OperationState,
    OperationStore,
)
from app.application.llm_scope import operation_budget_scope


class DeliveryStore(OperationStore, Protocol):
    async def claim_next(
        self,
        *,
        tools: tuple[str, ...],
        now: datetime,
        lease_seconds: int = 120,
        principal: str | None = None,
    ) -> OperationRecord | None: ...

    async def recover_expired(self, *, now: datetime) -> int: ...


class OperationCancelledError(Exception):
    pass


AuthorityCheck = Callable[[OperationRecord], Awaitable[None]]


class OperationContext:
    def __init__(
        self, store: DeliveryStore, record: OperationRecord, authorize: AuthorityCheck | None = None
    ) -> None:
        self.store, self.record = store, record
        self.service = OperationService(store)
        self.authorize = authorize

    async def check_cancelled(self) -> None:
        current = await self.service.get(self.record.principal, self.record.id)
        if current.cancel_requested:
            raise OperationCancelledError
        if current.state is not OperationState.RUNNING:
            raise ToolError(ErrorCode.UNCERTAIN_OUTCOME, "Worker ownership was lost.")
        if self.authorize is not None:
            await self.authorize(current)

    async def checkpoint(self, data: dict[str, Any]) -> None:
        """Persist safe effect references, then recheck cancellation and authority."""
        for _ in range(5):
            current = await self.service.get(self.record.principal, self.record.id)
            if current.state is not OperationState.RUNNING:
                raise ToolError(ErrorCode.UNCERTAIN_OUTCOME, "Worker ownership was lost.")
            # Receipts preserve completed work; they never authorize a new effect.
            # Retry a cancellation writer's revision without erasing its flag.
            updated = replace(
                current, result=data, revision=current.revision + 1, updated_at=datetime.now(UTC)
            )
            if await self.store.save(updated, expected_revision=current.revision):
                await self.check_cancelled()
                return
        raise ToolError(
            ErrorCode.UNCERTAIN_OUTCOME,
            "Concurrent updates prevented recording the effect receipt; reconcile before retrying.",
        )


@dataclass(frozen=True)
class OperationOutcome:
    state: OperationState
    data: dict[str, Any]


OperationHandler = Callable[[OperationContext], Awaitable[dict[str, Any] | OperationOutcome]]


class OperationRunner:
    def __init__(
        self,
        store: DeliveryStore,
        handlers: dict[str, OperationHandler],
        *,
        principal: str | None = None,
        authorize: AuthorityCheck | None = None,
        observe: Callable[[OperationRecord, OperationState, float], None] | None = None,
    ) -> None:
        self.store, self.handlers, self.principal = store, handlers, principal
        self.authorize = authorize
        self.observe = observe

    async def run_once(self) -> bool:
        import asyncio

        await self.store.recover_expired(now=datetime.now(UTC))
        record = await self.store.claim_next(
            tools=tuple(self.handlers),
            now=datetime.now(UTC),
            lease_seconds=600,
            principal=self.principal,
        )
        if record is None:
            return False
        began = monotonic()
        context = OperationContext(self.store, record, self.authorize)
        state = OperationState.SUCCEEDED
        try:
            with operation_budget_scope(record.principal, record.id):
                async with asyncio.timeout(540):
                    await context.check_cancelled()
                    output = await self.handlers[record.tool](context)
                    if isinstance(output, OperationOutcome):
                        state, result = output.state, output.data
                    else:
                        result = output
        except OperationCancelledError:
            state, result = OperationState.CANCELLED, {"cancelled": True}
        except ToolError as exc:
            state = (
                OperationState.UNCERTAIN
                if exc.code is ErrorCode.UNCERTAIN_OUTCOME
                else OperationState.FAILED
            )
            result = {"error": {"code": exc.code.value, "message": exc.message}}
        except Exception:
            # A provider may have accepted work before the connection failed. Never replay it.
            state, result = (
                OperationState.UNCERTAIN,
                {"error": {"code": ErrorCode.UNCERTAIN_OUTCOME.value}},
            )
        current = await context.service.get(record.principal, record.id)
        result = {**(current.result or {}), **result}
        if (
            state is OperationState.FAILED
            and result.get("error", {}).get("code") == ErrorCode.USER_ACTION_REQUIRED
        ):
            state = OperationState.NEEDS_USER_ACTION
        try:
            await context.service.transition(record.principal, record.id, state, result=result)
        except ToolError as exc:
            if exc.code is not ErrorCode.CONFLICT:
                raise
            # A lease recovery or cancellation writer won. Keep its durable state.
        if self.observe is not None:
            final = await context.service.get(record.principal, record.id)
            self.observe(record, final.state, monotonic() - began)
        return True
