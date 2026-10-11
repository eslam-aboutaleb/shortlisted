"""In-memory `AnswerBankRepository` - the answer bank for tests.

Stores banked answers as rows in a `MemorySession`, so a test
that writes through the bank and reads through a repository
sees the same durability rules the SQL repository implements:
an `add` is visible to the next read, and a test asserting
rollback behaviour gets it.

The similarity search is pure-Python cosine over the stored
vectors. A `BankedAnswer` carries no embedding - the domain
object is the record of what the candidate wrote, and a vector
is retrieval's business - so exactly as in SQL, the search
ranks whatever rows carry one and nothing until then.
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any

from app.domain.application_answer.answer_bank import (
    AnswerBankRepository,
    AnswerId,
    BankedAnswer,
)
from app.domain.application_answer.classification import QuestionCategory
from app.domain.common.ids import CandidateId
from app.domain.ports import FieldKind
from app.infrastructure.db.mappers.answer_bank import NO_FIELD_KIND, normalized_of
from app.infrastructure.db.repositories.in_memory._base import (
    MemoryRepository,
    MemorySession,
)


class InMemoryAnswerBankRepository(MemoryRepository, AnswerBankRepository):
    """In-memory `answer_bank` over a `MemorySession` of its own."""

    table = "answer_bank"

    def __init__(self, session: MemorySession | None = None) -> None:
        super().__init__(session if session is not None else MemorySession())

    async def add(self, answer: BankedAnswer) -> BankedAnswer:
        """Store one answer, visible to the next read."""
        await self._replace({"id": str(answer.id)}, _row_of(answer))
        return answer

    async def list_for(self, candidate_id: CandidateId) -> list[BankedAnswer]:
        """Every answer the candidate has banked, newest first."""
        rows = await self._all(candidate_id=str(candidate_id))
        return [_banked_of(row) for row in reversed(rows)]

    async def search_similar(
        self, candidate_id: CandidateId, embedding: list[float], *, limit: int
    ) -> list[BankedAnswer]:
        """The nearest banked answers by cosine distance, best first."""
        ranked = [
            (cosine(embedding, list(row.get("embedding") or ())), row)
            for row in await self._all(candidate_id=str(candidate_id))
            if row.get("embedding")
        ]
        ranked.sort(key=lambda pair: pair[0], reverse=True)
        return [_banked_of(row) for _distance, row in ranked[:limit]]

    async def update_fields(
        self,
        answer_id: str,
        *,
        candidate_id: CandidateId,
        answer: str | None = None,
        approve_at: datetime | None = None,
        withdraw_approval: bool = False,
    ) -> BankedAnswer | None:
        """Rewrite one answer's editable columns, or None when it is not theirs."""
        row = await self._find(id=str(answer_id), candidate_id=str(candidate_id))
        if row is None:
            return None
        if answer is not None:
            row["answer"] = answer
        if withdraw_approval:
            row["approved_at"] = None
        elif approve_at is not None and row.get("approved_at") is None:
            # The approval is recorded once, as in SQL: a re-approval keeps
            # the moment already stored rather than moving it to this one.
            row["approved_at"] = approve_at
        return _banked_of(row)

    async def delete(self, answer_id: str, *, candidate_id: CandidateId) -> bool:
        """Remove one answer, and report whether a row of theirs went."""
        rows = self._session.committed.setdefault(self.table, [])
        for index, row in enumerate(rows):
            if row.get("id") == str(answer_id) and row.get("candidate_id") == str(candidate_id):
                rows.pop(index)
                return True
        return False


def cosine(left: list[float], right: list[float]) -> float:
    """Cosine similarity, and 0 when either vector has no magnitude.

    Zero for a degenerate pair rather than a division error: a row with a
    zero vector is a row nobody embedded, and ranking it last is the
    honest answer the SQL query reaches by `NULL` too.
    """
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    norm = math.sqrt(sum(a * a for a in left)) * math.sqrt(sum(b * b for b in right))
    return dot / norm if norm else 0.0


def _row_of(answer: BankedAnswer) -> dict[str, Any]:
    return {
        "id": str(answer.id),
        "candidate_id": str(answer.candidate_id),
        "question": answer.question,
        "normalized_question": normalized_of(answer.question),
        "answer": answer.answer,
        "category": answer.category.value,
        "question_type": (
            answer.field_kind.value if answer.field_kind is not None else NO_FIELD_KIND
        ),
        "variants": list(answer.variants),
        "approved_at": answer.approved_at,
        "company": answer.company,
        "evidence_ids": list(answer.evidence_ids),
        "is_preferred": answer.is_preferred,
        "is_eeo": answer.is_eeo,
        "times_used": answer.times_used,
        "embedding": None,
    }


def _banked_of(row: dict[str, Any]) -> BankedAnswer:
    return BankedAnswer(
        id=AnswerId(str(row["id"])),
        candidate_id=CandidateId(str(row["candidate_id"])),
        question=str(row["question"]),
        answer=str(row["answer"]),
        category=QuestionCategory(str(row["category"])),
        field_kind=_field_kind_of(row),
        variants=tuple(row.get("variants") or ()),
        approved_at=row.get("approved_at"),
        evidence_ids=tuple(row.get("evidence_ids") or ()),
        is_preferred=bool(row.get("is_preferred", False)),
        is_eeo=bool(row.get("is_eeo", False)),
        company=row.get("company"),
        times_used=int(row.get("times_used", 0)),
    )


def _field_kind_of(row: dict[str, Any]) -> FieldKind | None:
    kind = str(row.get("question_type", NO_FIELD_KIND))
    return None if kind == NO_FIELD_KIND else FieldKind(kind)


__all__ = ["InMemoryAnswerBankRepository", "cosine"]
