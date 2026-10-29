"""Model calls retain fresh command authority and candidate service permissions."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, NoReturn

from app.application.capabilities.delivery import OperationContext
from app.application.connections.effective import require_service
from app.domain.connections.capability import ServiceType
from app.domain.ports import LLMProvider, LLMRequest, LLMResponse, UnitOfWork


@dataclass
class OperationModel:
    provider: LLMProvider
    context: OperationContext
    uow_factory: Callable[[], UnitOfWork]

    async def _guard(self) -> None:
        await self.context.check_cancelled()
        async with self.uow_factory() as uow:
            await require_service(uow, self.context.record.principal, ServiceType.MODELS)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        await self._guard()
        return await self.provider.complete(request)

    async def complete_structured(self, request: LLMRequest, schema: dict[str, Any]) -> LLMResponse:
        await self._guard()
        return await self.provider.complete_structured(request, schema)

    async def embed(self, texts: list[str], *, purpose: str = "embeddings") -> list[list[float]]:
        await self._guard()
        return await self.provider.embed(texts, purpose=purpose)

    async def is_reachable(self) -> bool:
        await self._guard()
        return await self.provider.is_reachable()


class UnavailableModel:
    def _fail(self, *_args: object) -> NoReturn:
        from app.application.capabilities.external import ErrorCode, ToolError

        raise ToolError(ErrorCode.UNAVAILABLE, "No model provider is configured.")

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self._fail(request)

    async def complete_structured(self, request: LLMRequest, schema: dict[str, Any]) -> LLMResponse:
        self._fail(request, schema)

    async def embed(self, texts: list[str], *, purpose: str = "embeddings") -> list[list[float]]:
        self._fail(texts, purpose)

    async def is_reachable(self) -> bool:
        return False
