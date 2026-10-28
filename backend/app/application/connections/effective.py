"""Candidate-scoped decisions and fresh authorization at provider call boundaries.

Deployment registration remains authoritative for compliance/configuration. A missing
candidate override inherits that deployment permission; a saved disable always wins.
Health observations never create permissions or verify a workflow.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from app.domain.common.errors import BlockedError, NeedsUserActionError
from app.domain.connections.capability import ConnectionCapability, ServiceType
from app.domain.ports import JobQuery, JobSource, RawJob, UnitOfWork


@dataclass(frozen=True)
class EffectiveCapability:
    supported: bool
    configured: bool
    enabled: bool
    authorized: bool
    reason: str | None


class CapabilityResolver(Protocol):
    async def resolve(self, service: ServiceType, *, configured: bool) -> EffectiveCapability: ...


@dataclass(frozen=True)
class EffectiveCapabilityResolver:
    uow_factory: Callable[[], UnitOfWork]
    candidate_id: str

    async def resolve(self, service: ServiceType, *, configured: bool) -> EffectiveCapability:
        async with self.uow_factory() as uow:
            cap = await uow.repositories.tool_connections.get(
                service, candidate_id=self.candidate_id
            )
        return resolve_connection(cap, configured=configured)


def resolve_connection(
    cap: ConnectionCapability | None, *, configured: bool
) -> EffectiveCapability:
    """A deployment-authorized adapter inherits permission until explicitly disabled."""
    enabled = cap.enabled if cap is not None else configured
    reason = (
        "USER_DISABLED"
        if cap is not None and not cap.enabled
        else ("CONFIGURATION_REQUIRED" if not configured else None)
    )
    return EffectiveCapability(True, configured, enabled, enabled and configured, reason)


async def require_service(uow: UnitOfWork, owner: str, service: ServiceType) -> None:
    """Check an already constructed adapter inside its caller's active transaction."""
    cap = await uow.repositories.tool_connections.get(service, candidate_id=owner)
    decision = resolve_connection(cap, configured=True)
    if not decision.authorized:
        raise BlockedError(
            f"{service.value} is disabled for your account", rule=decision.reason or "POLICY_BLOCK"
        )


@dataclass
class AuthorizedJobSource:
    source: JobSource
    resolver: CapabilityResolver

    name: str = field(init=False)

    def __post_init__(self) -> None:
        self.name = self.source.name

    @property
    def requires_credentials(self) -> bool:
        return self.source.requires_credentials

    async def _allowed(self) -> EffectiveCapability:
        # Check revocation before touching the adapter, including its config check.
        decision = await self.resolver.resolve(ServiceType.SEARCH, configured=True)
        if not decision.authorized:
            return decision
        return await self.resolver.resolve(
            ServiceType.SEARCH, configured=await self.source.is_configured()
        )

    async def is_configured(self) -> bool:
        return (await self._allowed()).authorized

    async def _require(self) -> None:
        decision = await self._allowed()
        if not decision.authorized:
            raise BlockedError(decision.reason or "POLICY_BLOCK")

    async def search(self, query: JobQuery) -> list[RawJob]:
        await self._require()
        return await self.source.search(query)

    async def get_job(self, job_url: str) -> RawJob:
        await self._require()
        return await self.source.get_job(job_url)

    async def supports_application(self) -> bool:
        return (await self._allowed()).authorized and await self.source.supports_application()

    async def close(self) -> None:
        # The deployment owns and closes the shared adapter.
        pass


def guard_sources(
    sources: tuple[JobSource, ...], resolver: CapabilityResolver
) -> tuple[JobSource, ...]:
    return tuple(AuthorizedJobSource(source, resolver) for source in sources)


class CapabilityUnavailableError(NeedsUserActionError):
    """An actionable setup/enablement refusal with a stable reason code."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.code = reason
