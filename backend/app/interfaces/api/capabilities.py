"""Fresh service authorization for adapters constructed by the API/worker root."""

from collections.abc import Awaitable, Callable

from fastapi import Request

from app.application.connections.effective import EffectiveCapabilityResolver
from app.application.system.stop_policy import STOP_RULE, StopPolicy
from app.domain.common.errors import BlockedError
from app.domain.common.ids import CandidateId
from app.domain.connections.capability import ServiceType
from app.domain.ports import UnitOfWork


def connection_authorizer(
    request: Request,
    candidate_id: CandidateId,
    service: ServiceType,
    uow_dependency: Callable[[], UnitOfWork],
) -> Callable[[], Awaitable[None]]:
    """Authorize an installed adapter on every call, without caching preferences.

    The caller has already constructed the adapter. This function does not
    discover support, accept scopes, or turn a health result into permission.
    """
    factory = getattr(request.state, "capability_uow_factory", None) or (
        request.app.dependency_overrides.get(uow_dependency, uow_dependency)
    )
    resolver = EffectiveCapabilityResolver(factory, str(candidate_id))

    async def authorize() -> None:
        if service == ServiceType.BROWSER:
            stop = StopPolicy.from_settings(request.app.state.settings)
            if stop.is_stopped(candidate_id) is not None:
                raise BlockedError("Browser execution is stopped", rule=STOP_RULE)
        decision = await resolver.resolve(service, configured=True)
        if not decision.authorized:
            raise BlockedError(
                f"{service.value.replace('_', ' ').title()} is disabled for your account",
                rule=decision.reason or "POLICY_BLOCK",
            )

    return authorize
