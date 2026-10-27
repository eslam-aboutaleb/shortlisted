"""Candidate-scoped read-only actionable work; no dismissal can hide unresolved state."""

from typing import Any, Literal

from fastapi import APIRouter, Depends

from app.application.work.items import WorkItemsPage, list_open_work
from app.infrastructure.db.repositories.sql.work import SqlWorkContextRepository
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.routers.deps import Depends_principal
from app.interfaces.api.routers.jobs import get_uow

Depends_uow = Depends(get_uow)

router = APIRouter(prefix="/work-items", tags=["work"])


@router.get("", response_model=WorkItemsPage)
async def work_items(
    *,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    status: Literal["open"] = "open",
    cursor: str | None = None,
    limit: int = 50,
) -> WorkItemsPage:
    del status  # Literal validation permits only the current open-state projection.
    async with uow:
        page = await list_open_work(
            repository=SqlWorkContextRepository(uow.session),
            candidate_id=str(principal.candidate_id),
            cursor=cursor,
            limit=limit,
        )
    return page
