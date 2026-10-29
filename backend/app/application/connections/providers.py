"""Deployment-owned provider construction; candidate permission is resolved separately."""

import asyncio
import hashlib
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from app.domain.connections.capability import ServiceType
from app.domain.ports import JobSource


@dataclass(frozen=True, slots=True)
class ProviderReadiness:
    service: ServiceType
    provider_id: str
    supported: bool
    configured: bool
    scopes: frozenset[str] = frozenset()
    reason: str | None = None
    test_only: bool = False
    configuration_mode: str = "restart_required"


@dataclass(frozen=True, slots=True)
class _Registration:
    builder: Callable[[], object] = field(repr=False)
    configured: Callable[[], Awaitable[bool]] = field(repr=False)
    scopes: frozenset[str]
    test_only: bool


class CapabilityProviderFactory:
    """One explicit registry per runtime; discovery does not construct adapters.

    Builders reuse existing provider adapters and credential stores. Registration
    is trusted composition, not an endpoint for installing model-selected code.
    Changing deployment registration requires rebuilding the process; candidate
    enablement and restrictions remain fresh database decisions.
    """

    def __init__(self, *, supported_services: frozenset[ServiceType] = frozenset()) -> None:
        self._supported = set(supported_services)
        self._providers: dict[tuple[ServiceType, str], _Registration] = {}

    def register(
        self,
        service: ServiceType,
        provider_id: str,
        *,
        builder: Callable[[], object],
        configured: Callable[[], Awaitable[bool]],
        scopes: frozenset[str],
        test_only: bool = False,
    ) -> None:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", provider_id):
            raise ValueError("Provider ID must be a bounded public identifier")
        key = (service, provider_id)
        if key in self._providers:
            raise ValueError("Provider is already registered; rebuild the runtime to replace it")
        self._supported.add(service)
        self._providers[key] = _Registration(builder, configured, scopes, test_only)

    def supports(self, service: ServiceType) -> bool:
        return service in self._supported

    async def describe(self, service: ServiceType, provider_id: str) -> ProviderReadiness:
        registered = self._providers.get((service, provider_id))
        if registered is None:
            return ProviderReadiness(service, provider_id, False, False, reason="NO_ADAPTER")
        try:
            configured = await asyncio.wait_for(registered.configured(), timeout=2)
            reason = None if configured else "CONFIGURATION_REQUIRED"
        except Exception:
            configured, reason = False, "PROVIDER_UNHEALTHY"
        return ProviderReadiness(
            service,
            provider_id,
            True,
            bool(configured),
            registered.scopes,
            reason,
            registered.test_only,
        )

    async def list(self, service: ServiceType) -> tuple[ProviderReadiness, ...]:
        keys = [key for key in self._providers if key[0] == service]
        return tuple(await asyncio.gather(*(self.describe(*key) for key in keys)))

    async def build(self, service: ServiceType, provider_id: str) -> object:
        readiness = await self.describe(service, provider_id)
        if not readiness.configured:
            raise LookupError(readiness.reason)
        return self._providers[(service, provider_id)].builder()


def source_provider_id(source: JobSource) -> str:
    name = re.sub(r"[^A-Za-z0-9_-]", "-", source.name)[:64] or "source"
    identity = str(getattr(source, "identity", "") or "")
    return f"{name}:{hashlib.sha256(identity.encode()).hexdigest()[:16]}"
