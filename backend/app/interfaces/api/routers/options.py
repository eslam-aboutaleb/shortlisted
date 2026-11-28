"""Dashboard options stored in the database: job feeds and MCP scopes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from app.domain.ports import UnitOfWork
from app.infrastructure.db import runtime_options as options
from app.interfaces.api.routers.deps import Depends_principal
from app.interfaces.api.routers.settings import get_uow

router = APIRouter(prefix="/settings/options", tags=["settings"], dependencies=[Depends_principal])
Depends_uow = Depends(get_uow)


class OptionsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    feeds: dict[str, bool] | None = None
    mcp_scopes: dict[str, bool] | None = None


@router.get("", summary="Job feeds and MCP scopes, as the dashboard shows them")
async def read_options(request: Request, uow: UnitOfWork = Depends_uow) -> dict[str, Any]:
    overrides = await options.load_overrides(uow.repositories.settings)
    return options.describe(request.app.state.settings, overrides)


@router.patch("", summary="Switch job feeds and MCP scopes")
async def patch_options(
    body: OptionsPatch,
    request: Request,
    uow: UnitOfWork = Depends_uow,
) -> dict[str, Any]:
    try:
        overrides = await options.save_changes(
            uow.repositories.settings,
            feeds=body.feeds,
            scopes=body.mcp_scopes,
            autopilot_enabled=request.app.state.settings.autopilot.enabled,
        )
    except options.OptionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await uow.commit()
    return options.describe(request.app.state.settings, overrides)
