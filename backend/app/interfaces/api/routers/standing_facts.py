"""Standing facts for the dashboard: the same store the host agent writes through record_answers."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.application.answers import standing_facts as service
from app.domain.common.errors import PermanentError
from app.domain.ports import UnitOfWork
from app.interfaces.api.routers.deps import Depends_principal
from app.interfaces.api.routers.profile import get_uow

router = APIRouter(prefix="/standing-facts", tags=["standing-facts"])
Depends_uow = Depends(get_uow)


class FactValue(BaseModel):
    value: str = Field(min_length=1, max_length=300)


@router.get("", summary="Standing facts: view, with CV-supported slots filled in")
async def read_standing_facts(
    principal: Any = Depends_principal, uow: UnitOfWork = Depends_uow
) -> dict[str, Any]:
    async with uow:
        result = await service.list_standing_facts(uow, principal.candidate_id)
        await uow.commit()
    return result


@router.put("/{key}", summary="Set or edit one standing fact")
async def put_standing_fact(
    key: str, body: FactValue, principal: Any = Depends_principal, uow: UnitOfWork = Depends_uow
) -> dict[str, Any]:
    from fastapi import HTTPException

    async with uow:
        try:
            view = await service.set_standing_fact(uow, principal.candidate_id, key, body.value)
        except PermanentError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        await uow.commit()
    return view


@router.delete("/{key}", summary="Clear one standing fact", status_code=204)
async def delete_standing_fact(
    key: str, principal: Any = Depends_principal, uow: UnitOfWork = Depends_uow
) -> None:
    async with uow:
        await service.clear_standing_fact(uow, principal.candidate_id, key)
        await uow.commit()
