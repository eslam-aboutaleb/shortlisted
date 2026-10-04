"""In-memory discovered-job store — the unit-test double.

Delegates to the in-memory `Job` repository's upsert, so
the dedup key and the upsert semantics are identical in
both implementations.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from app.domain.common.ids import CandidateId
from app.domain.job.job import Job
from app.infrastructure.db.mappers.job import job_to_record
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.repositories.in_memory.job import InMemoryJobRepository


class InMemoryJobStore:
    """In-memory `JobStore` over the shared `MemorySession`."""

    def __init__(self, session: MemorySession) -> None:
        self._jobs = InMemoryJobRepository(session)

    async def save_discovered(
        self,
        *,
        candidate_id: CandidateId,
        jobs: Sequence[Job],
        discovered_at: datetime,
    ) -> None:
        """Upsert `jobs` as discovered postings for the candidate."""
        for job in jobs:
            await self._jobs.upsert(
                job_to_record(
                    job,
                    candidate_id=candidate_id,
                    discovered_at=discovered_at,
                )
            )


__all__ = ["InMemoryJobStore"]
