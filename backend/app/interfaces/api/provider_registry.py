"""Shared API composition for provider-aware discovery across transports."""

from collections.abc import Callable

from fastapi import Request

from app.application.connections.availability import ProviderAvailability
from app.application.connections.effective import EffectiveCapabilityResolver
from app.application.connections.providers import CapabilityProviderFactory
from app.domain.ports import UnitOfWork


def provider_factory(request: Request) -> CapabilityProviderFactory:
    from app.infrastructure.connections.providers import build_capability_provider_factory
    from app.interfaces.api.routers.discovery import get_sources

    factory = getattr(request.app.state, "capability_provider_factory", None)
    if factory is None:
        factory = build_capability_provider_factory(
            settings=getattr(request.app.state, "settings", None),
            sources=get_sources(request),
            llm=getattr(request.app.state, "llm", None),
            model_injected=getattr(request.app.state, "model_provider_injected", False),
        )
    return factory


def provider_availability(
    request: Request, candidate_id: str, uow_factory: Callable[[], UnitOfWork]
) -> ProviderAvailability:
    return ProviderAvailability(
        provider_factory(request), EffectiveCapabilityResolver(uow_factory, candidate_id)
    )
