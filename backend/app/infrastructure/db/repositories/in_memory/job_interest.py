"""In-memory store for the "not interested" decisions — the unit-test double.

Same semantics as the SQL repository: `(candidate_id, job_id)` is the
key, so a re-mark replaces the one row rather than queueing a second,
and every read is scoped by the candidate. Rows are staged and land at
commit, so a test exercises the use case's transactional behaviour
rather than a special case.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.domain.common.ids import CandidateId, JobId
from app.domain.job.interest import NotInterestedDecision, NotInterestedRepository
from app.infrastructure.db.repositories.in_memory._base import (
    MemoryRepository,
    MemorySession,
)


class InMemoryNotInterestedRepository(MemoryRepository, NotInterestedRepository):
    """In-memory `job_not_interested` store over the shared `MemorySession`."""

    table = "job_not_interested"

    def __init__(self, session: MemorySession) -> None:
        super().__init__(session)

    async def get(
        self, job_id: JobId, *, candidate_id: CandidateId
    ) -> NotInterestedDecision | None:
        row = await self._find(candidate_id=str(candidate_id), job_id=str(job_id))
        return None if row is None else row["decision"]

    async def mark(self, decision: NotInterestedDecision) -> NotInterestedDecision:
        match = {
            "candidate_id": str(decision.candidate_id),
            "job_id": str(decision.job_id),
        }
        row = await self._find(**match) or self._staged(match)
        if row is None:
            self._session.stage(self.table, _to_row(decision))
            return decision
        # The first decision's instant survives a re-mark: the candidate
        # made up their mind when they made up their mind.
        stored = NotInterestedDecision(
            candidate_id=decision.candidate_id,
            job_id=decision.job_id,
            reason=decision.reason,
            decided_at=row["decision"].decided_at or decision.decided_at,
        )
        # Replaced in place rather than staged, so the write is
        # observable to the next read in the same way a committed column
        # is - which is what the SQL store gets from its own
        # transaction's reads.
        row["decision"] = stored
        return stored

    async def unmark(self, job_id: JobId, *, candidate_id: CandidateId) -> bool:
        match = {"candidate_id": str(candidate_id), "job_id": str(job_id)}
        removed = self._drop(self._session.committed.get(self.table, []), match)
        removed = self._drop(self._session.pending.get(self.table, []), match) or removed
        return removed

    async def marked_job_ids(
        self, candidate_id: CandidateId, job_ids: Sequence[JobId]
    ) -> frozenset[JobId]:
        wanted = {str(job_id) for job_id in job_ids}
        rows = await self._all(candidate_id=str(candidate_id))
        staged = [
            row
            for row in self._session.pending.get(self.table, [])
            if row.get("candidate_id") == str(candidate_id)
        ]
        marked = {row["job_id"] for row in (*rows, *staged)}
        return frozenset(JobId(job_id) for job_id in wanted & marked)

    def _staged(self, match: dict[str, str]) -> dict[str, Any] | None:
        """A row this transaction has already staged.

        A staged write is not yet in the committed rows a `_find` reads,
        so without this a decision marked twice in one transaction would
        queue two rows - the one thing the unique key forbids.
        """
        for row in self._session.pending.get(self.table, []):
            if all(row.get(key) == value for key, value in match.items()):
                return row
        return None

    def _drop(self, rows: list[dict[str, Any]], match: dict[str, str]) -> bool:
        """Remove the matching row from `rows`, reporting whether one went."""
        keep = [
            row for row in rows if not all(row.get(key) == value for key, value in match.items())
        ]
        removed = len(rows) != len(keep)
        if removed:
            rows[:] = keep
        return removed


def _to_row(decision: NotInterestedDecision) -> dict[str, Any]:
    """The index fields plus the decision itself, losslessly."""
    return {
        "candidate_id": str(decision.candidate_id),
        "job_id": str(decision.job_id),
        "decision": decision,
    }


__all__ = ["InMemoryNotInterestedRepository"]
