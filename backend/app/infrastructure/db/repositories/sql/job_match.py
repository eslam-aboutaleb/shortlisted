"""SQL `job_matches` repository (spec §15).

`uq_job_matches_job_id` is the authority: re-analysing a posting
replaces the stored analysis rather than adding a second row, so
a re-run of a discovery cycle is idempotent. The `FitScore`
fields that have no column of their own (`hard_failures`,
`required_match`, `preferred_match`) and the component
breakdown travel inside the `components` JSONB column, which is
that column's designed purpose — so this needs no migration.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.common.ids import CandidateId, JobId
from app.domain.matching.ports import JobMatchRecord, JobMatchRepository
from app.infrastructure.db.models import JobMatch as JobMatchModel


class SqlJobMatchRepository(JobMatchRepository):
    """Postgres-backed `job_matches` store."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def upsert(self, record: JobMatchRecord) -> JobMatchRecord:
        """Insert or update by `job_id`. Returns the stored record."""
        row = (
            await self._session.execute(
                select(JobMatchModel).where(JobMatchModel.job_id == uuid.UUID(str(record.job_id)))
            )
        ).scalar_one_or_none()
        if row is None:
            self._session.add(_to_model(record))
        else:
            _apply(row, record)
        return record

    async def get(self, *, job_id: JobId) -> JobMatchRecord | None:
        row = (
            await self._session.execute(
                select(JobMatchModel).where(JobMatchModel.job_id == uuid.UUID(str(job_id)))
            )
        ).scalar_one_or_none()
        return None if row is None else _to_record(row)

    async def list_for_candidate(
        self,
        *,
        candidate_id: CandidateId,
        limit: int = 50,
    ) -> list[JobMatchRecord]:
        """The candidate's stored analyses, highest weighted score first."""
        stmt = (
            select(JobMatchModel)
            .where(JobMatchModel.candidate_id == str(candidate_id))
            .order_by(JobMatchModel.weighted_score.desc(), JobMatchModel.job_id)
            .limit(max(limit, 0))
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [_to_record(row) for row in rows]


def _to_model(record: JobMatchRecord) -> JobMatchModel:
    return JobMatchModel(
        candidate_id=str(record.candidate_id),
        job_id=uuid.UUID(str(record.job_id)),
        score=float(record.score),
        weighted_score=record.weighted_score,
        components=dict(record.components),
        strengths=list(record.strengths),
        gaps=list(record.gaps),
        model_version=record.model_version,
        prompt_version=record.prompt_version,
        is_shortlisted=record.is_shortlisted,
        scored_at=record.scored_at,
    )


def _apply(row: JobMatchModel, record: JobMatchRecord) -> None:
    """Overwrite every mutable column of an existing row."""
    row.candidate_id = str(record.candidate_id)
    row.score = float(record.score)
    row.weighted_score = record.weighted_score
    row.components = dict(record.components)
    row.strengths = list(record.strengths)
    row.gaps = list(record.gaps)
    row.model_version = record.model_version
    row.prompt_version = record.prompt_version
    row.is_shortlisted = record.is_shortlisted
    scored_at = record.scored_at
    if scored_at is not None:
        # `scored_at` is non-nullable in the schema, so a re-analysis
        # that carries no timestamp keeps the row's existing one
        # rather than trying to write a null the column forbids.
        row.scored_at = scored_at


def _to_record(row: JobMatchModel) -> JobMatchRecord:
    return JobMatchRecord(
        candidate_id=CandidateId(row.candidate_id),
        job_id=JobId(str(row.job_id)),
        score=int(row.score),
        weighted_score=row.weighted_score,
        components=dict(row.components or {}),
        strengths=tuple(row.strengths or ()),
        gaps=tuple(row.gaps or ()),
        model_version=row.model_version,
        prompt_version=row.prompt_version,
        is_shortlisted=row.is_shortlisted,
        scored_at=row.scored_at,
    )


__all__ = ["SqlJobMatchRepository"]
