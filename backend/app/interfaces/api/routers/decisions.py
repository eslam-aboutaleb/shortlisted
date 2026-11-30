"""The candidate's standing decisions: read, record, remove."""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict

from app.domain.common.errors import PermanentError
from app.domain.job.user_decision import DECISION_KINDS, build_decision
from app.infrastructure.db.repositories.sql.user_decision import SqlUserDecisionRepository
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.routers.deps import Depends_principal
from app.interfaces.api.routers.jobs import get_uow

Depends_uow = Depends(get_uow)

router = APIRouter(prefix="/decisions", tags=["decisions"])


class DecisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str
    subject: str
    reason: str | None = None


@router.get("")
async def list_decisions(
    *,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    kind: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    if kind is not None and kind not in DECISION_KINDS:
        raise HTTPException(status_code=422, detail="Unknown decision kind.")
    async with uow:
        rows = await SqlUserDecisionRepository(uow.session).list(
            str(principal.candidate_id), kind=kind, limit=limit
        )
    return {"decisions": [row.to_dict() for row in rows]}


@router.put("")
async def record_decision(
    body: DecisionBody,
    *,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> dict[str, Any]:
    try:
        decision = build_decision(body.kind, body.subject, body.reason)
    except PermanentError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    async with uow:
        saved = await SqlUserDecisionRepository(uow.session).record(
            str(principal.candidate_id), decision
        )
        await uow.commit()
    return saved.to_dict()


@router.delete("")
async def remove_decision(
    kind: str,
    subject: str,
    *,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> dict[str, bool]:
    if kind not in DECISION_KINDS:
        raise HTTPException(status_code=422, detail="Unknown decision kind.")
    async with uow:
        removed = await SqlUserDecisionRepository(uow.session).remove(
            str(principal.candidate_id), kind, subject
        )
        await uow.commit()
    return {"removed": removed}
