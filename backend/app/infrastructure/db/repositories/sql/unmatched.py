"""SQL `UnmatchedQuestion` repository - the triage queue (plan 27).

Every unanswered question a run produced lands here, and the
column that matters is `question_text`: it holds an AES-256-GCM
envelope sealed by this repository and opened by nobody else.
The question a vendor asked is candidate data - it can name a
disability, a visa status, a salary - so it is stored exactly
the way `credentials` stores a secret and never in the clear.
`normalized_question` is the one plaintext column, and it is
the dedupe key rather than the question itself.

The dedupe is one statement with `ON CONFLICT DO NOTHING` on
`(candidate_id, normalized_question)`, and the row that wins is
the row that was already there: two runs asking the same
question at the same moment produce one queue entry, not two,
and the second caller still gets the stored row back.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, cast

from pydantic import TypeAdapter
from sqlalchemy import CursorResult, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.application_answer.classification import QuestionCategory
from app.domain.application_answer.unmatched import (
    UnmatchedQuestion,
    UnmatchedQuestionStore,
)
from app.domain.common.ids import ApplicationId, CandidateId
from app.domain.ports import FieldKind, SecretCipher
from app.infrastructure.db.mappers.unmatched import UnmatchedQuestionRecord
from app.infrastructure.db.models import UnmatchedQuestion as UnmatchedQuestionModel

#: The AAD namespace every envelope in this table is bound to. Distinct
#: from the credential and resume namespaces, so a row copied out of one
#: table cannot be decrypted as another.
_CONTEXT_NAMESPACE = "unmatched_question"

#: A row's `Mapped[datetime]` column, read as the value it holds.
#: `created_at` is declared with `declared_attr` on the shared base, so on
#: an instance the checker sees the descriptor rather than the value the
#: row carries. Validating crosses that gap instead of asserting it: a
#: value that is not a timestamp fails here, at the boundary, rather than
#: reaching the domain as a claim nobody checked.
_TIMESTAMP = TypeAdapter(datetime)


def question_context(question_id: str) -> str:
    """The authenticated context one queue entry's envelope is sealed under.

    The row's own id: it never changes, so a re-read after a migration or
    a key rotation decrypts with the same context it was written with.
    """
    return f"{_CONTEXT_NAMESPACE}:{question_id}"


def _entry_uuid(question_id: str) -> uuid.UUID | None:
    """The entry id as a UUID, or None when it names no row at all.

    An id the path carried that is not a UUID cannot match a row, so the
    lookup answers nothing rather than raising: the caller's refusal is
    then the use case's own - the same one a foreign id gets - instead of
    a driver error nobody translated. The in-memory store compares the
    strings directly and agrees for the same reason.
    """
    try:
        return uuid.UUID(question_id)
    except ValueError:
        return None


class SqlUnmatchedQuestionRepository(UnmatchedQuestionStore):
    """Postgres-backed triage queue, with the question text encrypted."""

    def __init__(self, session: AsyncSession, *, cipher: SecretCipher) -> None:
        self._session = session
        self._cipher = cipher

    async def record(self, question: UnmatchedQuestion) -> UnmatchedQuestion:
        """Store the question, or return the row an equivalent one owns."""
        await self._session.execute(
            pg_insert(UnmatchedQuestionModel)
            .values(_values_of(question, cipher=self._cipher))
            .on_conflict_do_nothing(index_elements=["candidate_id", "normalized_question"])
        )
        return await self._stored(
            candidate_id=question.candidate_id,
            normalized_question=question.normalized_question,
        )

    async def find(
        self, question_id: str, *, candidate_id: CandidateId
    ) -> UnmatchedQuestion | None:
        """The queue entry, or None when the candidate has no such row."""
        entry_id = _entry_uuid(question_id)
        if entry_id is None:
            return None
        row = await self._one(
            UnmatchedQuestionModel.id == entry_id,
            UnmatchedQuestionModel.candidate_id == str(candidate_id),
        )
        return _question_of(row, cipher=self._cipher) if row is not None else None

    async def list_pending(self, candidate_id: CandidateId) -> list[UnmatchedQuestion]:
        """Every unanswered question, oldest first."""
        rows = (
            (
                await self._session.execute(
                    select(UnmatchedQuestionModel)
                    .where(
                        UnmatchedQuestionModel.candidate_id == str(candidate_id),
                        UnmatchedQuestionModel.banked_at.is_(None),
                    )
                    .order_by(UnmatchedQuestionModel.created_at, UnmatchedQuestionModel.id)
                )
            )
            .scalars()
            .all()
        )
        return [_question_of(row, cipher=self._cipher) for row in rows]

    async def mark_banked(
        self, question_id: str, *, candidate_id: CandidateId, banked_at: datetime
    ) -> UnmatchedQuestion | None:
        """Record that the candidate answered this question into the bank."""
        entry_id = _entry_uuid(question_id)
        if entry_id is None:
            return None
        result = await self._session.execute(
            update(UnmatchedQuestionModel)
            .where(
                UnmatchedQuestionModel.id == entry_id,
                UnmatchedQuestionModel.candidate_id == str(candidate_id),
            )
            .values(banked_at=banked_at)
            .execution_options(synchronize_session="fetch")
        )
        if not cast(CursorResult[Any], result).rowcount:
            return None
        return await self.find(question_id, candidate_id=candidate_id)

    async def _one(self, *conditions: Any) -> UnmatchedQuestionModel | None:
        return (
            await self._session.execute(select(UnmatchedQuestionModel).where(*conditions))
        ).scalar_one_or_none()

    async def _stored(
        self, *, candidate_id: CandidateId, normalized_question: str
    ) -> UnmatchedQuestion:
        row = await self._one(
            UnmatchedQuestionModel.candidate_id == str(candidate_id),
            UnmatchedQuestionModel.normalized_question == normalized_question,
        )
        if row is None:  # pragma: no cover - the insert above guarantees a row
            raise LookupError("the question was stored but cannot be read back")
        return _question_of(row, cipher=self._cipher)


def _values_of(question: UnmatchedQuestion, *, cipher: SecretCipher) -> dict[str, Any]:
    """The row's columns, with the question text sealed.

    The envelope is bound to the row's own id, so the write that sealed it
    is the only read that opens it.
    """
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
        "id": uuid.UUID(record.id),
        "candidate_id": record.candidate_id,
        "application_id": uuid.UUID(record.application_id),
        "question_text": cipher.encrypt(record.question_text, context=question_context(record.id)),
        "normalized_question": record.normalized_question,
        "field_type": record.field_type,
        "category": record.category,
        "created_at": record.created_at,
        "banked_at": record.banked_at,
    }


def _created_at(row: UnmatchedQuestionModel) -> datetime:
    """The row's own `created_at`, which the server stamped on insert.

    It is the timestamp the first `record` wrote, not the moment this read
    happened, so a question that recurs keeps the created_at it was
    deduplicated under.
    """
    return _TIMESTAMP.validate_python(row.created_at)


def _question_of(row: UnmatchedQuestionModel, *, cipher: SecretCipher) -> UnmatchedQuestion:
    """A stored row, opened: the envelope is decrypted and nothing else is."""
    return UnmatchedQuestion(
        id=str(row.id),
        candidate_id=CandidateId(row.candidate_id),
        application_id=ApplicationId(str(row.application_id)),
        question_text=cipher.decrypt(row.question_text, context=question_context(str(row.id))),
        field_type=FieldKind(row.field_type),
        category=QuestionCategory(row.category),
        created_at=_created_at(row),
        banked_at=row.banked_at,
    )


__all__ = ["SqlUnmatchedQuestionRepository", "question_context"]
