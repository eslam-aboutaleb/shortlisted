"""The SQL receipt store for AUTOPILOT: append-only, UTC-day counted."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.domain.common.ids import ApplicationId, CandidateId, JobId
from app.infrastructure.db.models import AutopilotEvent


class SqlAutopilotEventLog:
    """Writes receipts and answers the daily-cap question from them.

    The count is derived from the receipts, not kept beside them: the
    history and the counter are the same rows, so they cannot disagree.
    """

    def __init__(self, engine: AsyncEngine) -> None:
        self.sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def record(
        self,
        *,
        candidate_id: CandidateId,
        event: str,
        dry_run: bool,
        at: datetime,
        application_id: ApplicationId | None = None,
        job_id: JobId | None = None,
        detail: dict[str, object] | None = None,
    ) -> None:
        async with self.sessions.begin() as session:
            session.add(
                AutopilotEvent(
                    id=str(uuid4()),
                    candidate_id=str(candidate_id),
                    application_id=(str(application_id) if application_id is not None else None),
                    job_id=str(job_id) if job_id is not None else None,
                    event=event,
                    dry_run=dry_run,
                    detail=detail or {},
                    created_at=at,
                )
            )

    async def count_today(self, *, candidate_id: CandidateId, event: str, at: datetime) -> int:
        day_start = datetime.combine(at.date(), time.min, tzinfo=at.tzinfo)
        day_end = day_start + timedelta(days=1)
        async with self.sessions.begin() as session:
            result = await session.execute(
                select(func.count())
                .select_from(AutopilotEvent)
                .where(
                    AutopilotEvent.candidate_id == str(candidate_id),
                    AutopilotEvent.event == event,
                    AutopilotEvent.created_at >= day_start,
                    AutopilotEvent.created_at < day_end,
                )
            )
            return int(result.scalar_one())
