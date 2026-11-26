"""Provider availability limits discovery without claiming workflow verification."""

import pytest
from tests.integration._persistent_uow import PersistentUnitOfWork

from app.application.connections.availability import ProviderAvailability
from app.application.connections.effective import EffectiveCapabilityResolver
from app.application.connections.providers import CapabilityProviderFactory
from app.domain.connections.capability import ProviderPreference, ServiceType
from app.infrastructure.db.repositories.in_memory._base import MemorySession


@pytest.mark.asyncio
async def test_account_restrictions_change_search_and_read_tool_visibility_independently():
    shared = MemorySession()

    def work():
        return PersistentUnitOfWork(shared)

    async def configured():
        return True

    factory = CapabilityProviderFactory()
    factory.register(
        ServiceType.SEARCH,
        "board",
        builder=object,
        configured=configured,
        scopes=frozenset({"search", "inspect_job"}),
    )
    a = ProviderAvailability(factory, EffectiveCapabilityResolver(work, "a"))
    b = ProviderAvailability(factory, EffectiveCapabilityResolver(work, "b"))
    assert (await a.for_tool("search_jobs")).authorized
    async with work() as uow:
        assert await uow.repositories.tool_connections.configure_provider(
            ProviderPreference(
                ServiceType.SEARCH, "board", allowed_scopes=frozenset({"inspect_job"})
            ),
            candidate_id="a",
            expected_revision=0,
        )
        await uow.commit()
    assert (await a.for_tool("search_jobs")).reason == "SCOPE_RESTRICTED"
    assert (await a.for_tool("verify_job")).authorized
    assert (await a.for_tool("list_jobs")).authorized
    assert (await b.for_tool("search_jobs")).authorized


@pytest.mark.asyncio
async def test_unavailable_reason_names_the_cause_in_actionable_words():
    shared = MemorySession()

    def work():
        return PersistentUnitOfWork(shared)

    async def configured():
        return True

    factory = CapabilityProviderFactory()
    factory.register(
        ServiceType.SEARCH,
        "board",
        builder=object,
        configured=configured,
        scopes=frozenset({"search", "inspect_job"}),
    )
    availability = ProviderAvailability(factory, EffectiveCapabilityResolver(work, "a"))

    # A usable tool has no reason.
    assert await availability.unavailable_reason("search_jobs") is None

    async with work() as uow:
        assert await uow.repositories.tool_connections.configure_provider(
            ProviderPreference(
                ServiceType.SEARCH, "board", allowed_scopes=frozenset({"inspect_job"})
            ),
            candidate_id="a",
            expected_revision=0,
        )
        await uow.commit()
    assert (
        await availability.unavailable_reason("search_jobs")
        == "the connected provider is not allowed this operation"
    )
    # MODELS has no registered adapter here at all.
    assert (
        await availability.unavailable_reason("tailor_resume")
        == "no provider for it is installed in this deployment"
    )
