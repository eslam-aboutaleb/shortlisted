"""Revocation must apply to already constructed provider handles."""

from unittest.mock import AsyncMock

import pytest
from tests.integration._persistent_uow import PersistentUnitOfWork

from app.domain.common.errors import BlockedError
from app.domain.connections.capability import (
    ConnectionCapability,
    ConnectionStatus,
    ServiceType,
)
from app.domain.ports import JobQuery
from app.infrastructure.db.repositories.in_memory._base import MemorySession

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
async def test_revocation_blocks_queued_source_calls_and_preserves_other_candidate():
    from app.application.connections.effective import (
        EffectiveCapabilityResolver,
        guard_sources,
    )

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
                ServiceType.SEARCH,
                "Search",
                ConnectionStatus.DISCONNECTED,
                enabled=False,
            ),
            candidate_id="a",
        )
        await uow.commit()
    for call in (
        a.search(JobQuery(keywords=("engineer",))),
        a.get_job("https://example.test/job"),
    ):
        with pytest.raises(BlockedError, match="USER_DISABLED"):
            await call
    assert await a.is_configured() is False
    await b.search(JobQuery(keywords=("engineer",)))
    assert source.search.await_count == 2
    source.get_job.assert_not_called()


@pytest.mark.asyncio
async def test_provider_revocation_and_scope_restrictions_are_fresh_and_account_scoped():
    from app.application.connections.effective import (
        EffectiveCapabilityResolver,
        guard_sources,
    )
    from app.application.connections.providers import source_provider_id
    from app.domain.connections.capability import ProviderPreference

    shared = MemorySession()

    def factory():
        return PersistentUnitOfWork(shared)

    source, second = AsyncMock(), AsyncMock()
    for index, adapter in enumerate((source, second)):
        adapter.name, adapter.identity = f"fixture{index}", "public-board"
        adapter.is_configured.return_value = True
        adapter.search.return_value = []
    a, sibling = guard_sources(
        (source, second), EffectiveCapabilityResolver(factory, "a")
    )
    b = guard_sources((source,), EffectiveCapabilityResolver(factory, "b"))[0]
    query = JobQuery(keywords=("engineer",))
    await a.search(query)
    async with factory() as uow:
        assert await uow.repositories.tool_connections.configure_provider(
            ProviderPreference(
                ServiceType.SEARCH, source_provider_id(source), enabled=False
            ),
            candidate_id="a",
            expected_revision=0,
        )
        await uow.commit()
    with pytest.raises(BlockedError, match="PROVIDER_DISABLED"):
        await a.search(query)
    await sibling.search(query)
    await b.search(query)
    assert source.search.await_count == 2
    assert second.search.await_count == 1
    async with factory() as uow:
        assert not await uow.repositories.tool_connections.configure_provider(
            ProviderPreference(ServiceType.SEARCH, source_provider_id(source)),
            candidate_id="a",
            expected_revision=0,
        )
        assert await uow.repositories.tool_connections.configure_provider(
            ProviderPreference(
                ServiceType.SEARCH,
                source_provider_id(source),
                allowed_scopes=frozenset({"inspect_job"}),
            ),
            candidate_id="a",
            expected_revision=1,
        )
        await uow.commit()
    with pytest.raises(BlockedError, match="SCOPE_RESTRICTED"):
        await a.search(query)
    await a.get_job("https://example.test/job")
    source.get_job.assert_awaited_once()
