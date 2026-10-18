"""SQL discovered-job store (spec §14).

The `JobStore` port persists normalized postings. It
delegates to the `Job` repository's upsert, so the
`(candidate_id, fingerprint)` unique constraint — not
this code — is the dedup authority: the same fingerprint
twice updates the existing row instead of duplicating
it. Candidate scoping needs no migration: the `jobs`
table has carried `candidate_id` since the phase-1
schema, and the repository scopes every access by it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.common.ids import CandidateId
from app.domain.job.job import Job
from app.domain.ports import JobRecord
from app.infrastructure.db.mappers.job import job_to_record
from app.infrastructure.db.repositories.sql.job import SqlJobRepository


class SqlJobStore:
    """Postgres-backed `JobStore` port."""

    def __init__(self, session: AsyncSession) -> None:
        self._jobs = SqlJobRepository(session)

    async def save_discovered(
        self,
        *,
        candidate_id: CandidateId,
        jobs: Sequence[Job],
        discovered_at: datetime,
    ) -> Sequence[JobRecord]:
        """Upsert `jobs`, returning the records as they were stored.

        What the caller is told is the stored identity, not the
        offered one: a posting seen by an earlier cycle keeps the
        id its analyses are keyed by, so a caller that writes
        those analyses must use the id the row carries rather
        than the one this cycle minted.
        """
        stored: list[JobRecord] = []
        for job in jobs:
            previous = await self._jobs.get_by_fingerprint(
                job.fingerprint, candidate_id=candidate_id
            )
            incoming = job_to_record(job, candidate_id=candidate_id, discovered_at=discovered_at)
            if previous is not None:
                incoming = replace(incoming, status=previous.status)
            stored.append(await self._jobs.upsert(incoming))
        return stored


__all__ = ["SqlJobStore"]
