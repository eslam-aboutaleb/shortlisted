"""In-memory `UnmatchedQuestion` store - the unit-test double.

Same semantics as the SQL repository, and the same encryption:
the question is sealed into an envelope before it reaches the
row and opened on the way out, so a test can assert both
halves - that the plaintext never touches storage and that the
store still hands back the question it was given.

The dedupe is the same rule the unique constraint gives the
SQL side: the first row for a `(candidate_id, normalized
question)` pair wins and keeps its own id, so recording the
same question twice changes nothing.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from app.domain.application_answer.classification import QuestionCategory
from app.domain.application_answer.unmatched import (
    UnmatchedQuestion,
    UnmatchedQuestionStore,
)
from app.domain.common.ids import ApplicationId, CandidateId
from app.domain.ports import FieldKind, SecretCipher
from app.infrastructure.db.mappers.unmatched import UnmatchedQuestionRecord
from app.infrastructure.db.repositories.in_memory._base import (
    MemoryRepository,
    MemorySession,
)
from app.infrastructure.db.repositories.sql.unmatched import question_context


class InMemoryUnmatchedQuestionRepository(MemoryRepository, UnmatchedQuestionStore):
    """In-memory triage queue over a `MemorySession` of its own."""

    table = "unmatched_questions"

    def __init__(self, session: MemorySession | None = None, *, cipher: SecretCipher) -> None:
        super().__init__(session if session is not None else MemorySession())
        self._cipher = cipher

    async def record(self, question: UnmatchedQuestion) -> UnmatchedQuestion:
        """Store the question, or return the row an equivalent one owns."""
        stored = await self._find(
            candidate_id=str(question.candidate_id),
            normalized_question=question.normalized_question,
        )
        if stored is not None:
            return _question_of(stored, cipher=self._cipher)
        # A fresh id is an insert, exactly as in SQL: the dedupe is the
        # normalized question, never the id, so two questions that happen
        # to share one are still two rows.
        self._session.committed.setdefault(self.table, []).append(
            _row_of(question, cipher=self._cipher)
        )
        return question

    async def find(
        self, question_id: str, *, candidate_id: CandidateId
    ) -> UnmatchedQuestion | None:
        """The queue entry, or None when the candidate has no such row."""
        row = await self._find(id=question_id, candidate_id=str(candidate_id))
        return _question_of(row, cipher=self._cipher) if row is not None else None

    async def list_pending(self, candidate_id: CandidateId) -> list[UnmatchedQuestion]:
        """Every unanswered question, oldest first."""
        rows = [
            row
            for row in await self._all(candidate_id=str(candidate_id))
            if row.get("banked_at") is None
        ]
        rows.sort(key=lambda row: str(row.get("created_at", "")))
        return [_question_of(row, cipher=self._cipher) for row in rows]

    async def mark_banked(
        self, question_id: str, *, candidate_id: CandidateId, banked_at: datetime
    ) -> UnmatchedQuestion | None:
        """Record that the candidate answered this question into the bank."""
        row = await self._find(id=question_id, candidate_id=str(candidate_id))
        if row is None:
            return None
        row["banked_at"] = banked_at
        return _question_of(row, cipher=self._cipher)


def _row_of(question: UnmatchedQuestion, *, cipher: SecretCipher) -> dict[str, Any]:
    """The stored row: an envelope, never the question."""
    record = UnmatchedQuestionRecord(
        id=question.id,
        candidate_id=str(question.candidate_id),
        application_id=str(question.application_id),
        question_text=question.question_text,
        normalized_question=question.normalized_question,
        field_type=question.field_type.value,
        category=question.category.value,
        created_at=question.created_at,
        banked_at=question.banked_at,
    )
    return {
        "id": record.id,
        "candidate_id": record.candidate_id,
        "application_id": record.application_id,
        "question_text": cipher.encrypt(record.question_text, context=question_context(record.id)),
        "normalized_question": record.normalized_question,
        "field_type": record.field_type,
        "category": record.category,
        "created_at": record.created_at,
        "banked_at": record.banked_at,
    }


def _question_of(row: dict[str, Any], *, cipher: SecretCipher) -> UnmatchedQuestion:
    """A stored row, opened: the envelope is decrypted and nothing else is."""
    return UnmatchedQuestion(
        id=str(row["id"]),
        candidate_id=CandidateId(str(row["candidate_id"])),
        application_id=ApplicationId(str(row["application_id"])),
        question_text=cipher.decrypt(
            row["question_text"], context=question_context(str(row["id"]))
        ),
        field_type=FieldKind(str(row["field_type"])),
        category=QuestionCategory(str(row["category"])),
        created_at=row["created_at"],
        banked_at=row.get("banked_at"),
    )


__all__ = ["InMemoryUnmatchedQuestionRepository"]
