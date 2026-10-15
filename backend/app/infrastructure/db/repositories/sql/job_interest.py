"""SQL store for the candidate's "not interested" decisions (plan 41 B).

`(candidate_id, job_id)` is the key: the unique constraint is the
authority, so a re-mark updates the one row rather than inserting a
second, and a decision belongs to exactly one candidate. Every method
puts the candidate in the `WHERE` rather than checking it afterwards,
so another candidate's decision is simply not in the rows that match.

`marked_job_ids` chunks its `IN` list. A listing asks about every row it
scanned, which is bounded but not tiny, and an unbounded parameter list
is a query the database has to plan from scratch.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any, cast

from sqlalchemy import CursorResult, delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.common.ids import CandidateId, JobId
from app.domain.job.interest import NotInterestedDecision, NotInterestedRepository
from app.infrastructure.db.mappers.job_interest import model_to_decision
from app.infrastructure.db.models import JobNotInterested as JobNotInterestedModel

#: How many ids one `IN` clause asks about. The scan that feeds this read
#: is bounded by the router's own page limits, so this is a constant
#: size rather than a growing one.
_MARKED_CHUNK: int = 500


def _uuid(value: JobId) -> uuid.UUID | None:
    """A job id as the column's UUID, or `None` when it is not one.

    A malformed id names no row, so it reads as absent rather than
    raising: the caller's answer is the same for an id that was never
    issued and one that is not even a UUID.
    """
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


class SqlNotInterestedRepository(NotInterestedRepository):
    """Postgres-backed store for `job_not_interested`."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(
        self, job_id: JobId, *, candidate_id: CandidateId
    ) -> NotInterestedDecision | None:
        job_uuid = _uuid(job_id)
        if job_uuid is None:
            return None
        row = (
            await self._session.execute(
                select(JobNotInterestedModel).where(
                    JobNotInterestedModel.candidate_id == str(candidate_id),
                    JobNotInterestedModel.job_id == job_uuid,
                )
            )
        ).scalar_one_or_none()
        return model_to_decision(row) if row is not None else None

    async def mark(self, decision: NotInterestedDecision) -> NotInterestedDecision:
        job_uuid = _uuid(decision.job_id)
        if job_uuid is None:
            return decision
        row = (
            await self._session.execute(
                select(JobNotInterestedModel).where(
                    JobNotInterestedModel.candidate_id == str(decision.candidate_id),
                    JobNotInterestedModel.job_id == job_uuid,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            row = JobNotInterestedModel(
                id=uuid.uuid4(),
                candidate_id=str(decision.candidate_id),
                job_id=job_uuid,
                reason=decision.reason,
            )
            self._session.add(row)
            await self._session.flush()
            # `created_at` is stamped by the database, so the stored
            # decision's instant is the row's own rather than this
            # process's idea of the time.
            await self._session.refresh(row)
        else:
            row.reason = decision.reason
            await self._session.flush()
        return model_to_decision(row)

    async def unmark(self, job_id: JobId, *, candidate_id: CandidateId) -> bool:
        job_uuid = _uuid(job_id)
        if job_uuid is None:
            return False
        result = await self._session.execute(
            delete(JobNotInterestedModel).where(
                JobNotInterestedModel.candidate_id == str(candidate_id),
                JobNotInterestedModel.job_id == job_uuid,
            )
        )
        return (cast(CursorResult[Any], result).rowcount or 0) > 0

    async def marked_job_ids(
        self, candidate_id: CandidateId, job_ids: Sequence[JobId]
    ) -> frozenset[JobId]:
        uuids = {uuid for job_id in job_ids if (uuid := _uuid(job_id)) is not None}
        marked: set[JobId] = set()
        for start in range(0, len(uuids), _MARKED_CHUNK):
            chunk = sorted(uuids)[start : start + _MARKED_CHUNK]
            if not chunk:
                continue
            rows = (
                await self._session.execute(
                    select(JobNotInterestedModel.job_id).where(
                        JobNotInterestedModel.candidate_id == str(candidate_id),
                        JobNotInterestedModel.job_id.in_(chunk),
                    )
                )
            ).scalars()
            marked.update(JobId(str(value)) for value in rows)
        return frozenset(marked)


__all__ = ["SqlNotInterestedRepository"]
