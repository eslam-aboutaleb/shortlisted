"""In-memory `job_matches` store — the unit-test double.

Same semantics as the SQL repository: `job_id` is the unique
key, so a second analysis of the same posting replaces the
first, and `list_for_candidate` returns the highest weighted
score first.
"""

from __future__ import annotations

from typing import Any

from app.domain.common.ids import CandidateId, JobId
from app.domain.matching.ports import JobMatchRecord, JobMatchRepository
from app.infrastructure.db.repositories.in_memory._base import (
    MemoryRepository,
    MemorySession,
)


class InMemoryJobMatchRepository(MemoryRepository, JobMatchRepository):
    """In-memory `job_matches` store over the shared `MemorySession`."""

    table = "job_matches"

    def __init__(self, session: MemorySession) -> None:
        super().__init__(session)

    async def upsert(self, record: JobMatchRecord) -> JobMatchRecord:
        """Insert or replace by `job_id`. Returns the stored record."""
        match = {"job_id": str(record.job_id)}
        if await self._find(**match) is not None:
            await self._replace(match, _to_row(record))
        else:
            self._session.stage(self.table, _to_row(record))
        return record

    async def get(self, *, job_id: JobId) -> JobMatchRecord | None:
        row = await self._find(job_id=str(job_id))
        return None if row is None else row["record"]

    async def list_for_candidate(
        self,
        *,
        candidate_id: CandidateId,
        limit: int = 50,
    ) -> list[JobMatchRecord]:
        """The candidate's stored analyses, highest weighted score first."""
        rows = [
            row
            for row in self._session.committed_rows(self.table)
            if row.get("candidate_id") == str(candidate_id)
        ]
        rows.sort(key=lambda row: (-row["weighted_score"], row["job_id"]))
        return [row["record"] for row in rows[: max(limit, 0)]]


def _to_row(record: JobMatchRecord) -> dict[str, Any]:
    """The index fields plus the record itself, losslessly."""
    return {
        "job_id": str(record.job_id),
        "candidate_id": str(record.candidate_id),
        "weighted_score": record.weighted_score,
        "record": record,
    }


__all__ = ["InMemoryJobMatchRepository"]
