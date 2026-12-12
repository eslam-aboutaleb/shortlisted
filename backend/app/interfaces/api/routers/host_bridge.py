"""Candidate-scoped dashboard host acknowledgement status."""

from typing import Any

from fastapi import APIRouter, Request

from app.infrastructure.host_bridge import updates
from app.interfaces.api.routers.deps import Depends_principal

router = APIRouter(prefix="/host-bridge", tags=["host-bridge"])


@router.get("")
async def status(request: Request, principal: Any = Depends_principal) -> dict[str, Any]:
    config = request.app.state.settings.host_bridge
    if not config.enabled:
        return {"enabled": False, "events": []}
    return {"enabled": True, "adapter": "codex", **await updates(str(principal.candidate_id))}
