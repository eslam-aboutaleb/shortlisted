"""Postgres store for the candidate's standing decisions."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import cast

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.job.user_decision import UserDecision, subject_key
from app.infrastructure.db.models import UserDecisionRow


def _decision(row: UserDecisionRow) -> UserDecision:
    # `created_at` is a `declared_attr`, which mypy reads as the descriptor it is
    # declared as rather than the `datetime` it yields on a row.
    return UserDecision(
        kind=row.kind,
        subject=row.subject,
        reason=row.reason,
        decided_at=cast(datetime, row.created_at),
    )


class SqlUserDecisionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(self, candidate_id: str, decision: UserDecision) -> UserDecision:
        """Insert the decision; a repeat keeps the first time and takes the newest words."""
        key = subject_key(decision.kind, decision.subject)
        statement = (
            insert(UserDecisionRow)
            .values(
                candidate_id=candidate_id,
                kind=decision.kind,
                subject=decision.subject,
                subject_key=key,
                reason=decision.reason,
            )
            .on_conflict_do_update(
                constraint="uq_user_decisions_candidate_kind_subject",
                set_={"subject": decision.subject, "reason": decision.reason},
            )
            .returning(UserDecisionRow)
        )
        row = (await self._session.execute(statement)).scalar_one()
        return _decision(row)

    async def remove(self, candidate_id: str, kind: str, subject: str) -> bool:
        result = await self._session.execute(
            delete(UserDecisionRow).where(
                UserDecisionRow.candidate_id == candidate_id,
                UserDecisionRow.kind == kind,
                UserDecisionRow.subject_key == subject_key(kind, subject),
            )
        )
        return bool(result.rowcount)  # type: ignore[attr-defined]

    async def list(
        self, candidate_id: str, *, kind: str | None = None, limit: int = 100
    ) -> Sequence[UserDecision]:
        query = select(UserDecisionRow).where(UserDecisionRow.candidate_id == candidate_id)
        if kind is not None:
            query = query.where(UserDecisionRow.kind == kind)
        rows = await self._session.execute(
            query.order_by(UserDecisionRow.created_at.desc()).limit(max(1, min(limit, 500)))
        )
        return [_decision(row) for row in rows.scalars()]


__all__ = ["SqlUserDecisionRepository"]
