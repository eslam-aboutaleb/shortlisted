"""In-memory store for the user's standing decisions: the unit-test double.

Same semantics as the SQL store: one row per `(candidate, kind, subject key)`, a
repeat keeps the first time and takes the newest words, and reads are scoped to
the candidate.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from app.domain.job.user_decision import UserDecision, subject_key
from app.infrastructure.db.repositories.in_memory._base import MemoryRepository, MemorySession


class InMemoryUserDecisionRepository(MemoryRepository):
    table = "user_decisions"

    def __init__(self, session: MemorySession) -> None:
        super().__init__(session)

    def _rows(self) -> list[dict[str, Any]]:
        return [
            *self._session.committed_rows(self.table),
            *self._session.pending.get(self.table, []),
        ]

    async def record(self, candidate_id: str, decision: UserDecision) -> UserDecision:
        key = subject_key(decision.kind, decision.subject)
        for row in self._rows():
            if (row["candidate_id"], row["kind"], row["key"]) == (candidate_id, decision.kind, key):
                updated = replace(
                    decision, decided_at=row["decision"].decided_at or decision.decided_at
                )
                row["decision"] = updated
                return updated
        stored = replace(decision, decided_at=datetime.now(UTC))
        self._session.stage(
            self.table,
            {"candidate_id": candidate_id, "kind": decision.kind, "key": key, "decision": stored},
        )
        return stored

    async def remove(self, candidate_id: str, kind: str, subject: str) -> bool:
        key = subject_key(kind, subject)
        removed = False
        for rows in (
            self._session.committed.get(self.table, []),
            self._session.pending.get(self.table, []),
        ):
            keep = [
                r
                for r in rows
                if (r["candidate_id"], r["kind"], r["key"]) != (candidate_id, kind, key)
            ]
            removed = removed or len(keep) != len(rows)
            rows[:] = keep
        return removed

    async def list(
        self, candidate_id: str, *, kind: str | None = None, limit: int = 100
    ) -> Sequence[UserDecision]:
        rows = [
            r["decision"]
            for r in self._rows()
            if r["candidate_id"] == candidate_id and (kind is None or r["kind"] == kind)
        ]
        rows.sort(key=lambda d: d.decided_at or datetime.min.replace(tzinfo=UTC), reverse=True)
        return rows[: max(1, min(limit, 500))]


__all__ = ["InMemoryUserDecisionRepository"]
