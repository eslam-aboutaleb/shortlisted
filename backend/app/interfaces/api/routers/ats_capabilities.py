from typing import Any

from fastapi import APIRouter

from app.infrastructure.ats.capability_report import capability_report
from app.interfaces.api.routers.deps import Depends_principal

router = APIRouter(prefix="/ats", tags=["ats"])


@router.get("/capabilities")
async def get_capabilities(principal: Any = Depends_principal) -> dict[str, Any]:  # noqa: ARG001
    return capability_report()
