"""SQL `CareerFact` repository."""

from __future__ import annotations

import uuid
from typing import Any, cast

from sqlalchemy import CursorResult, delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.candidate.career import CareerFact, FactCategory
from app.domain.common.ids import CandidateId, FactId, ResumeId
from app.infrastructure.db.mappers.candidate import (
    fact_to_domain,
    fact_to_model,
)
from app.infrastructure.db.models import CareerFact as CareerFactModel


class SqlCareerFactRepository:
    """Postgres-backed `CareerFact` store."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, fact_id: FactId, *, candidate_id: CandidateId) -> CareerFact | None:
        row = (
            await self._session.execute(
                select(CareerFactModel).where(
                    CareerFactModel.id == uuid.UUID(str(fact_id)),
                    CareerFactModel.candidate_id == str(candidate_id),
                )
            )
        ).scalar_one_or_none()
        return fact_to_domain(row) if row is not None else None

    async def add(self, fact: CareerFact) -> CareerFact:
        self._session.add(fact_to_model(fact))
        return fact

    async def add_many(self, facts: list[CareerFact]) -> list[CareerFact]:
        for fact in facts:
            await self.add(fact)
        return facts

    async def list_for_candidate(
        self,
        *,
        candidate_id: CandidateId,
        category: FactCategory | None = None,
    ) -> list[CareerFact]:
        stmt = select(CareerFactModel).where(CareerFactModel.candidate_id == str(candidate_id))
        if category is not None:
            stmt = stmt.where(CareerFactModel.category == category.value)
        # A stable order so embedding and retrieval are deterministic.
        stmt = stmt.order_by(
            CareerFactModel.started_on.desc().nulls_last(),
            CareerFactModel.title,
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [fact_to_domain(row) for row in rows]

    async def delete_for_resume(self, *, candidate_id: CandidateId, resume_id: ResumeId) -> int:
        """Replace-on-reupload: facts derived from the old parse are dropped.

        The resume a fact came from is stored on the row (derived from the
        fact's first CV-text evidence span by the mapper), so this deletes
        exactly the facts the re-upload replaces.
        """
        result = await self._session.execute(
            delete(CareerFactModel).where(
                CareerFactModel.candidate_id == str(candidate_id),
                CareerFactModel.resume_id == uuid.UUID(str(resume_id)),
            )
        )
        return cast(CursorResult[Any], result).rowcount or 0


__all__ = ["SqlCareerFactRepository"]
