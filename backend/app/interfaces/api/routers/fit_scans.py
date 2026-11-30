"""The candidate's explicit fit-scan requests.

Recommendations are a judgement. With no model key the judgement is the host
agent's, and the host agent only looks when asked: the dashboard's "Start
scan" button, or the `/recommend` command in the agent that hosts this plugin.
This router is the ask, and the state the dashboard polls.

It answers one question honestly: has somebody been asked to look, and has an
answer come back? It never reports a scan as complete, because a scan is
finished when the candidate stops asking for batches, and nothing here can
know that.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId
from app.infrastructure.db.models import FitScan as FitScanModel
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.routers.deps import Depends_principal

router = APIRouter(prefix="/fit-scans", tags=["fit scans"])

#: How many postings one request asks the host agent to judge.
DEFAULT_REQUEST: int = 20
MAX_REQUEST: int = 50


def get_uow() -> SqlAlchemyUnitOfWork:
    """FastAPI dependency: a transaction boundary."""
    return SqlAlchemyUnitOfWork()


Depends_uow = Depends(get_uow)


class FitScanPayload(BaseModel):
    """One scan request and how far it has got."""

    scan_id: str
    status: str
    jobs_requested: int
    jobs_reviewed: int
    requested_at: datetime | None = None
    answered_at: datetime | None = None


class FitScanListResponse(BaseModel):
    """The candidate's scans, newest first."""

    items: list[FitScanPayload] = Field(default_factory=list)


def _candidate(principal: Any) -> CandidateId:
    """The authenticated candidate, as the domain's id."""
    return CandidateId(str(principal.candidate_id))


def _payload(row: FitScanModel) -> FitScanPayload:
    return FitScanPayload(
        scan_id=str(row.id),
        status=row.status,
        jobs_requested=int(row.jobs_requested),
        jobs_reviewed=int(row.jobs_reviewed),
        requested_at=row.requested_at,
        answered_at=row.answered_at,
    )


@router.post("", response_model=FitScanPayload)
async def request_scan(
    *,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    jobs: int = DEFAULT_REQUEST,
) -> FitScanPayload:
    """Ask the host agent to judge the next batch of postings.

    A request that is already waiting is returned rather than duplicated: the
    candidate pressing the button twice asks the same question, and two rows
    would tell the host agent there is twice as much to do.
    """
    candidate_id = _candidate(principal)
    if jobs < 1 or jobs > MAX_REQUEST:
        raise PermanentError(f"jobs must be between 1 and {MAX_REQUEST}")
    async with uow:
        waiting = (
            await uow.session.execute(
                select(FitScanModel)
                .where(
                    FitScanModel.candidate_id == str(candidate_id),
                    FitScanModel.status == "REQUESTED",
                )
                .order_by(FitScanModel.requested_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if waiting is not None:
            return _payload(waiting)
        row = FitScanModel(
            candidate_id=str(candidate_id),
            status="REQUESTED",
            jobs_requested=jobs,
            jobs_reviewed=0,
            requested_at=datetime.now(UTC),
        )
        uow.session.add(row)
        await uow.session.flush()
        payload = _payload(row)
        await uow.commit()
    return payload


@router.get("/latest", response_model=FitScanPayload | None)
async def latest_scan(
    *,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> FitScanPayload | None:
    """The candidate's newest scan, or nothing if they have never asked."""
    candidate_id = _candidate(principal)
    async with uow:
        row = (
            await uow.session.execute(
                select(FitScanModel)
                .where(FitScanModel.candidate_id == str(candidate_id))
                .order_by(FitScanModel.requested_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        return _payload(row)


@router.get("", response_model=FitScanListResponse)
async def list_scans(
    *,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    limit: int = Query(20, ge=1, le=100),
) -> FitScanListResponse:
    """The candidate's scans, newest first."""
    candidate_id = _candidate(principal)
    async with uow:
        rows = (
            await uow.session.execute(
                select(FitScanModel)
                .where(FitScanModel.candidate_id == str(candidate_id))
                .order_by(FitScanModel.requested_at.desc())
                .limit(limit)
            )
        ).scalars()
        return FitScanListResponse(items=[_payload(row) for row in rows])


__all__ = ["router"]
