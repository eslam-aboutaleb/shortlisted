"""A read-only feed of the agent's recent operations, for the Activity page."""

from typing import Any

from fastapi import APIRouter, Request

from app.application.capabilities.operations import OperationService
from app.interfaces.api.routers.deps import Depends_principal
from app.interfaces.api.routers.mcp_facade import _operations

router = APIRouter(prefix="/activity", tags=["activity"])


@router.get("")
async def activity(
    request: Request, limit: int = 30, principal: Any = Depends_principal
) -> dict[str, Any]:
    service: OperationService = _operations(request)
    return {"operations": await service.recent(str(principal.candidate_id), limit)}
