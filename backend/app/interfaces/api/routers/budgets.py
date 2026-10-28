"""Candidate-owned, read-only model spending status."""

from typing import Any

from fastapi import APIRouter, Request

from app.domain.llm_budget import BudgetScope
from app.infrastructure.db.engine import build_engine
from app.infrastructure.llm.budget import SqlBudgetLedger
from app.interfaces.api.routers.deps import Depends_principal

router = APIRouter(prefix="/budgets", tags=["budgets"])


@router.get("/llm")
async def llm_budget(request: Request, principal: Any = Depends_principal) -> dict[str, Any]:
    settings = request.app.state.settings
    engine = build_engine(settings)
    try:
        return await SqlBudgetLedger(engine, settings.llm.budget).status(
            BudgetScope(str(principal.candidate_id))
        )
    finally:
        await engine.dispose()
