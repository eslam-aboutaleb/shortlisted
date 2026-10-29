"""Deployment provider identities and readiness never imply candidate permission."""

from unittest.mock import AsyncMock, Mock

import pytest

from app.application.connections.providers import CapabilityProviderFactory
from app.domain.connections.capability import ServiceType


async def test_registration_is_keyed_by_service_and_provider_without_building_on_discovery():
    factory = CapabilityProviderFactory()
    source, model = object(), object()
    source_builder, model_builder = Mock(return_value=source), Mock(return_value=model)
    factory.register(
        ServiceType.SEARCH,
        "shared",
        builder=source_builder,
        configured=AsyncMock(return_value=True),
        scopes=frozenset({"search"}),
    )
    factory.register(
        ServiceType.MODELS,
        "shared",
        builder=model_builder,
        configured=AsyncMock(return_value=True),
        scopes=frozenset({"generate"}),
    )
    described = await factory.describe(ServiceType.SEARCH, "shared")
    assert described.supported and described.configured
    assert described.scopes == frozenset({"search"})
    assert described.configuration_mode == "restart_required"
    source_builder.assert_not_called()
    model_builder.assert_not_called()
    assert await factory.build(ServiceType.SEARCH, "shared") is source
    assert await factory.build(ServiceType.MODELS, "shared") is model


async def test_absent_and_unconfigured_providers_never_build_or_claim_readiness():
    factory = CapabilityProviderFactory()
    missing = await factory.describe(ServiceType.EMAIL, "missing")
    assert not missing.supported and missing.reason == "NO_ADAPTER"
    builder = Mock()
    factory.register(
        ServiceType.MODELS,
        "proxy",
        builder=builder,
        configured=AsyncMock(return_value=False),
        scopes=frozenset({"generate"}),
    )
    unavailable = await factory.describe(ServiceType.MODELS, "proxy")
    assert unavailable.supported and not unavailable.configured
    assert unavailable.reason == "CONFIGURATION_REQUIRED"
    with pytest.raises(LookupError):
        await factory.build(ServiceType.MODELS, "proxy")
    builder.assert_not_called()


async def test_provider_configuration_failures_are_sanitized_and_not_cached():
    factory = CapabilityProviderFactory()
    check = AsyncMock(side_effect=[RuntimeError("secret-key-in-provider-error"), True])
    factory.register(
        ServiceType.SEARCH,
        "configured",
        builder=Mock(),
        configured=check,
        scopes=frozenset({"search"}),
    )
    failed = await factory.describe(ServiceType.SEARCH, "configured")
    assert failed.reason == "PROVIDER_UNHEALTHY" and "secret" not in repr(failed)
    assert (await factory.describe(ServiceType.SEARCH, "configured")).configured


def test_duplicate_registration_requires_an_explicit_runtime_rebuild():
    factory = CapabilityProviderFactory()
    for index in range(2):
        if index:
            with pytest.raises(ValueError, match="already registered"):
                factory.register(
                    ServiceType.SEARCH,
                    "same",
                    builder=Mock(),
                    configured=AsyncMock(),
                    scopes=frozenset(),
                )
        else:
            factory.register(
                ServiceType.SEARCH,
                "same",
                builder=Mock(),
                configured=AsyncMock(),
                scopes=frozenset(),
            )
