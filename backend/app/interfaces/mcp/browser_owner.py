"""Consume optional browser commands only inside the API that owns live runs."""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

from fastapi import FastAPI, Request
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.application.application.interrupts import HmacTokenSigner
from app.application.capabilities.browser import ManagedBrowserCommands
from app.application.capabilities.delivery import (
    OperationContext,
    OperationHandler,
    OperationOutcome,
    OperationRunner,
)
from app.application.capabilities.external import ErrorCode, ToolError
from app.application.capabilities.model import UnavailableModel
from app.application.capabilities.operations import (
    OperationRecord,
    OperationService,
    OperationState,
)
from app.application.system.stop_policy import StopPolicy
from app.domain.common.ids import ApplicationId, CandidateId
from app.domain.ports import UnitOfWork
from app.infrastructure.browser.execution_lease import SqlBrowserExecutionLease
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.repositories.sql.capability_operations import SqlOperationStore
from app.infrastructure.db.repositories.sql.mcp_grants import SqlGrantStore
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.observability.mcp import observe_operation
from app.interfaces.api.routers import applications
from app.interfaces.mcp.apply import DeterministicApplyCommands
from app.workers.mcp_operations import require_authority

logger = logging.getLogger(__name__)


class ApiBrowserConsumer:
    def __init__(self, api: FastAPI) -> None:
        self.api = api
        self.engine = build_engine(api.state.settings)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.store = SqlOperationStore(self.sessions)
        self.lease = SqlBrowserExecutionLease(self.engine)
        self.owner_id = getattr(api.state, "browser_worker_id", None) or str(uuid4())
        api.state.browser_worker_id = self.owner_id
        registry = api.state.run_registry

        def uow_factory() -> SqlAlchemyUnitOfWork:
            return SqlAlchemyUnitOfWork(engine=self.engine)

        async def acquire(application: str, candidate: str) -> bool:
            return await self.lease.acquire(application, candidate, self.owner_id)

        async def release(application: str, candidate: str) -> None:
            await self.lease.release(application, candidate, self.owner_id)

        async def engine(
            work: UnitOfWork, job: Any, owner: CandidateId, context: OperationContext
        ) -> Any:
            async def authorize() -> None:
                await context.check_cancelled()

            # Over MCP the caller is the reasoner: it reads the plan and
            # answers every question itself, so a fill must never call the
            # app's model. A configured gateway without credentials would
            # otherwise turn an ordinary fill into a provider crash, and even
            # a working one would silently spend the app's model budget on a
            # path the operator runs through their own client.
            return await applications._engine(
                uow=cast(SqlAlchemyUnitOfWork, work),
                request=Request({"type": "http", "app": api, "headers": []}),
                job=job,
                candidate_id=owner,
                target_host=applications._host_of(job.apply_url or ""),
                additional_authorize=authorize,
                llm_override=UnavailableModel(),
            )

        commands = ManagedBrowserCommands(
            uow_factory=uow_factory,
            registry=registry,
            engine_factory=engine,
            acquire=acquire,
            signer=HmacTokenSigner(api.state.settings.security.master_key.encode()),
            spent=applications.get_spent_tokens(
                Request({"type": "http", "app": api, "headers": []})
            ),
            ui_base_url=api.state.settings.mcp_server.ui_base_url,
        )
        apply_commands = DeterministicApplyCommands(
            uow_factory=uow_factory,
            registry=registry,
            engine_factory=engine,
            acquire=acquire,
            release=release,
            signer=HmacTokenSigner(api.state.settings.security.master_key.encode()),
            db_engine=self.engine,
            request_factory=lambda: Request({"type": "http", "app": api, "headers": []}),
            ui_base_url=api.state.settings.mcp_server.ui_base_url,
        )
        handlers = {**commands.handlers(), **apply_commands.handlers()}

        async def authorize(record: OperationRecord) -> None:
            await require_authority(record, api.state.settings, SqlGrantStore(self.sessions))
            if StopPolicy.from_settings(api.state.settings).is_stopped(
                CandidateId(record.principal)
            ):
                raise ToolError(ErrorCode.POLICY_BLOCKED, "The application stop switch is active.")

        async def dispatch(context: OperationContext) -> OperationOutcome:
            try:
                handler: OperationHandler = handlers[context.record.tool]
                result = await handler(context)
                if isinstance(result, OperationOutcome):
                    return result
                return OperationOutcome(OperationState.SUCCEEDED, result)
            except (Exception, asyncio.CancelledError) as exc:
                logger.warning(
                    "MCP browser operation %s (%s) failed: %r",
                    context.record.tool,
                    context.record.id,
                    exc,
                )
                record = await context.service.get(context.record.principal, context.record.id)
                if (record.result or {}).get("browser_session_id") and not await self.close_bound(
                    record
                ):
                    raise ToolError(
                        ErrorCode.UNCERTAIN_OUTCOME, "Browser cleanup requires reconciliation."
                    ) from None
                raise

        self.runner = OperationRunner(
            self.store,
            dict.fromkeys(handlers, dispatch),
            authorize=authorize,
            observe=observe_operation,
        )

    async def poll(self) -> None:
        await self._cancel_requested()
        await self.runner.run_once()

    async def close_bound(self, record: OperationRecord) -> bool:
        registry = self.api.state.run_registry
        identity = ApplicationId(str((record.result or {}).get("application_id", "")))
        async with registry.submit_guard(identity):
            entry = registry.get(identity)
            if entry is None or str(entry.run.checkpoint.session_id) != (record.result or {}).get(
                "browser_session_id"
            ):
                return False
            await entry.run.session.close()
            registry.remove(identity)
            await self.lease.release(str(identity), record.principal, self.owner_id)
            for _ in range(5):
                current = await self.store.get(record.principal, record.id)
                if current is None:
                    return False
                saved = await self.store.save(
                    replace(
                        current,
                        result={**(current.result or {}), "opened_browser": False, "stopped": True},
                        updated_at=datetime.now(UTC),
                    ),
                    expected_revision=current.revision,
                )
                if saved:
                    return True
            return False

    async def _cancel_requested(self) -> None:
        for record in await self.store.browser_cancellations():
            if await self.close_bound(record):
                await OperationService(self.store).transition(
                    record.principal,
                    record.id,
                    OperationState.CANCELLED,
                    result={**(record.result or {}), "opened_browser": False, "stopped": True},
                )


@contextlib.asynccontextmanager
async def managed_browser_lifespan(api: FastAPI) -> AsyncIterator[None]:
    config = api.state.settings.mcp_server
    if not config.enabled or not config.browser_enabled:
        yield
        return
    consumer = ApiBrowserConsumer(api)
    stopped = asyncio.Event()

    async def poll() -> None:
        while not stopped.is_set():
            try:
                await consumer.poll()
            except Exception:
                logger.warning("MCP browser polling failed; retained work requires reconciliation")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stopped.wait(), timeout=1)

    task = asyncio.create_task(poll(), name="mcp-api-browser-owner")
    try:
        yield
    finally:
        stopped.set()
        try:
            await asyncio.wait_for(task, timeout=10)
        except TimeoutError:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await consumer.engine.dispose()
