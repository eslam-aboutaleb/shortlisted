"""Durable mutation receipts omit token/CV/provider contents and preserve final outcomes."""

from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.application.capabilities.delivery import OperationRunner
from app.application.capabilities.operations import OperationService
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.models import McpOperationAudit
from app.infrastructure.db.repositories.sql.capability_operations import (
    SqlOperationStore,
)
from app.infrastructure.observability.mcp import observe_operation
from app.infrastructure.observability.metrics import render_metrics

pytestmark = pytest.mark.integration


async def test_safe_audit_and_bounded_metrics_follow_acceptance_and_completion(
    settings,
):
    engine = build_engine(settings)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    store = SqlOperationStore(sessions)
    owner = str(uuid4())
    secret = "cv-and-provider-secret-do-not-record"

    async def handler(context):
        return {"private_fixture": secret}

    try:
        service = OperationService(store)
        accepted, _ = await service.start(
            owner, "search_jobs", "audit", {"query": secret}
        )
        await service.start(owner, "search_jobs", "audit", {"query": secret})
        runner = OperationRunner(
            store, {"search_jobs": handler}, principal=owner, observe=observe_operation
        )
        assert await runner.run_once()
        async with sessions() as session:
            rows = list(
                await session.scalars(
                    select(McpOperationAudit)
                    .where(McpOperationAudit.operation_id == accepted.id)
                    .order_by(McpOperationAudit.created_at)
                )
            )
            assert [row.event for row in rows] == ["accepted", "running", "succeeded"]
            assert all(
                row.principal == owner and row.tool == "search_jobs" for row in rows
            )
            assert secret not in str([row.__dict__ for row in rows])
        rendered = render_metrics()[0].decode()
        assert (
            'jobagent_mcp_operations_total{state="succeeded",tool="search_jobs"}'
            in rendered
        )
        assert secret not in rendered and owner not in rendered
    finally:
        await engine.dispose()
