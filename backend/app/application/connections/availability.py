"""Fresh provider prerequisites for tool discovery; domain policy still guards execution."""

from dataclasses import dataclass

from app.application.connections.effective import EffectiveCapability, EffectiveCapabilityResolver
from app.application.connections.providers import CapabilityProviderFactory
from app.domain.connections.capability import ServiceType

# Reads and stop/pause operations need no external provider. Keep cancellation
# visible after revocation so accepted work remains inspectable and stoppable.
REQUIREMENTS: dict[str, tuple[ServiceType, str]] = {
    "search_jobs": (ServiceType.SEARCH, "search"),
    "verify_job": (ServiceType.SEARCH, "inspect_job"),
    "rate_resume": (ServiceType.MODELS, "generate"),
    "tailor_resume": (ServiceType.MODELS, "generate"),
    "prepare_application": (ServiceType.MODELS, "generate"),
    "fill_application": (ServiceType.BROWSER, "fill"),
}


@dataclass(frozen=True)
class ProviderAvailability:
    providers: CapabilityProviderFactory
    resolver: EffectiveCapabilityResolver

    async def for_tool(self, name: str) -> EffectiveCapability:
        requirement = REQUIREMENTS.get(name)
        if requirement is None:
            return EffectiveCapability(True, True, True, True, None)
        service, scope = requirement
        if not self.providers.supports(service):
            return EffectiveCapability(False, False, False, False, "NO_ADAPTER")
        descriptors = await self.providers.list(service)
        decisions = []
        for descriptor in descriptors:
            decision = await self.resolver.resolve(
                service,
                configured=descriptor.configured,
                provider_id=descriptor.provider_id,
                required_scope=scope,
            )
            if decision.authorized and scope not in descriptor.scopes:
                decision = EffectiveCapability(
                    True, descriptor.configured, decision.enabled, False, "SCOPE_RESTRICTED"
                )
            if decision.authorized:
                return decision
            decisions.append(decision)
        if not decisions:
            return await self.resolver.resolve(service, configured=False)
        return next(
            (
                d
                for d in decisions
                if d.reason in {"USER_DISABLED", "PROVIDER_DISABLED", "SCOPE_RESTRICTED"}
            ),
            decisions[0],
        )

    async def can_use_tool(self, name: str) -> bool:
        return (await self.for_tool(name)).authorized
