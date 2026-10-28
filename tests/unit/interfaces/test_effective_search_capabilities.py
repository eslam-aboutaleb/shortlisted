"""Revocation must apply to already constructed provider handles."""

from unittest.mock import AsyncMock

import pytest
from tests.integration._persistent_uow import PersistentUnitOfWork

from app.domain.common.errors import BlockedError
from app.domain.connections.capability import ConnectionCapability, ConnectionStatus, ServiceType
from app.domain.ports import JobQuery
from app.infrastructure.db.repositories.in_memory._base import MemorySession

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
async def test_revocation_blocks_queued_source_calls_and_preserves_other_candidate():
    from app.application.connections.effective import EffectiveCapabilityResolver, guard_sources

    shared = MemorySession()

    def factory():
        return PersistentUnitOfWork(shared)

    source = AsyncMock()
    source.name = "fixture"
    source.requires_credentials = False
    source.is_configured.return_value = True
    source.search.return_value = []
    a = guard_sources((source,), EffectiveCapabilityResolver(factory, "a"))[0]
    b = guard_sources((source,), EffectiveCapabilityResolver(factory, "b"))[0]
    await a.search(JobQuery(keywords=("engineer",)))
    async with factory() as uow:
        await uow.repositories.tool_connections.upsert(
            ConnectionCapability(
                ServiceType.SEARCH, "Search", ConnectionStatus.DISCONNECTED, enabled=False
            ),
            candidate_id="a",
        )
        await uow.commit()
    for call in (a.search(JobQuery(keywords=("engineer",))), a.get_job("https://example.test/job")):
        with pytest.raises(BlockedError, match="USER_DISABLED"):
            await call
    assert await a.is_configured() is False
    await b.search(JobQuery(keywords=("engineer",)))
    assert source.search.await_count == 2
    source.get_job.assert_not_called()
