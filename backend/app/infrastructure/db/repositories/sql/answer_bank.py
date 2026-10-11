"""SQL `AnswerBankRepository` - the answer bank (plan 27).

Reads and writes `answer_bank`, the table the bank domain has
always had and no repository ever served, so no answer could
be written into it by anything but the migration that created
it. This is that repository.

The mapping is the whole job: a `BankedAnswer` carries the
question, the answer, the variants it matches under, the
approval that lets it serve, the employer it was written for
and the evidence it was grounded in - and the table now has a
column for each of them. The one translation is the column's
name for the field kind, `question_type`.

The similarity search is the domain's semantic tier made real:
cosine distance over the pgvector column, restricted to rows
that carry an embedding at all, because a banked answer with
no vector is a row the writer left un-embedded and ranking it
would decide by `NULL`.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.application_answer.answer_bank import (
    AnswerBankRepository,
    AnswerId,
    BankedAnswer,
)
from app.domain.application_answer.classification import QuestionCategory
from app.domain.common.ids import CandidateId
from app.domain.ports import FieldKind
from app.infrastructure.db.mappers.answer_bank import NO_FIELD_KIND, AnswerBankRecord
from app.infrastructure.db.models import AnswerBank as AnswerBankModel


class SqlAnswerBankRepository(AnswerBankRepository):
    """Postgres-backed `AnswerBankRepository`."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, answer: BankedAnswer) -> BankedAnswer:
        """Store one answer, flushed so the row is visible in this transaction."""
        self._session.add(_model_of(answer))
        await self._session.flush()
        return answer

    async def list_for(self, candidate_id: CandidateId) -> list[BankedAnswer]:
        """Every answer the candidate has banked, newest first."""
        rows = (
            (
                await self._session.execute(
                    select(AnswerBankModel)
                    .where(AnswerBankModel.candidate_id == str(candidate_id))
                    .order_by(AnswerBankModel.created_at.desc(), AnswerBankModel.id)
                )
            )
            .scalars()
            .all()
        )
        return [_banked_of(row) for row in rows]

    async def search_similar(
        self, candidate_id: CandidateId, embedding: list[float], *, limit: int
    ) -> list[BankedAnswer]:
        """The nearest banked answers by cosine distance, best first.

        Restricted to embedded rows and scoped to the candidate: the
        distance ordering is the semantic tier's ranking, and a row with
        no vector would be ranked by `NULL` rather than by its text.
        """
        rows = (
            (
                await self._session.execute(
                    select(AnswerBankModel)
                    .where(
                        AnswerBankModel.candidate_id == str(candidate_id),
                        AnswerBankModel.embedding.is_not(None),
                    )
                    .order_by(AnswerBankModel.embedding.cosine_distance(embedding))
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return [_banked_of(row) for row in rows]

    async def update_fields(
        self,
        answer_id: str,
        *,
        candidate_id: CandidateId,
        answer: str | None = None,
        approve_at: datetime | None = None,
        withdraw_approval: bool = False,
    ) -> BankedAnswer | None:
        """Rewrite one answer's editable columns, or None when it is not theirs.

        The candidate scope is in the lookup, so a foreign id updates
        nothing - the same honest nothing a read would find. Approval is
        written only when it is asked for: re-approving keeps the moment
        already recorded, and withdrawing clears it. The row's
        `updated_at` moves on its own, because the model stamps it.
        """
        row = await self._row(candidate_id=candidate_id, answer_id=answer_id)
        if row is None:
            return None
        if answer is not None:
            row.answer_text = answer
        if withdraw_approval:
            row.approved_at = None
        elif approve_at is not None and row.approved_at is None:
            # The approval is recorded once: a re-approval keeps the moment
            # already on the row rather than moving it to this request's.
            row.approved_at = approve_at
        await self._session.flush()
        return _banked_of(row)

    async def delete(self, answer_id: str, *, candidate_id: CandidateId) -> bool:
        """Remove one answer, and report whether a row of theirs went.

        False for an id that is not the principal's, identical to one that
        was never issued, so a delete cannot be used to probe.
        """
        row = await self._row(candidate_id=candidate_id, answer_id=answer_id)
        if row is None:
            return False
        await self._session.delete(row)
        await self._session.flush()
        return True

    async def _row(self, *, candidate_id: CandidateId, answer_id: str) -> AnswerBankModel | None:
        return (
            await self._session.execute(
                select(AnswerBankModel).where(
                    AnswerBankModel.id == answer_id,
                    AnswerBankModel.candidate_id == str(candidate_id),
                )
            )
        ).scalar_one_or_none()


def _record_of(answer: BankedAnswer) -> AnswerBankRecord:
    """A banked answer as its persistence record."""
    return AnswerBankRecord(
        id=str(answer.id),
        candidate_id=str(answer.candidate_id),
        question=answer.question,
        answer=answer.answer,
        category=answer.category.value,
        variants=tuple(answer.variants),
        approved_at=answer.approved_at,
        evidence_ids=tuple(answer.evidence_ids),
        is_preferred=answer.is_preferred,
        is_eeo=answer.is_eeo,
        company=answer.company,
        times_used=answer.times_used,
        question_type=(answer.field_kind.value if answer.field_kind is not None else NO_FIELD_KIND),
    )


def _model_of(answer: BankedAnswer) -> AnswerBankModel:
    """A banked answer as a row, including its question variants."""
    record = _record_of(answer)
    return AnswerBankModel(
        id=record.id,
        candidate_id=record.candidate_id,
        question_text=record.question,
        answer_text=record.answer,
        category=record.category,
        question_type=record.question_type,
        variants=list(record.variants),
        approved_at=record.approved_at,
        company=record.company,
        evidence_ids=list(record.evidence_ids),
        is_preferred=record.is_preferred,
        is_eeo=record.is_eeo,
        times_used=record.times_used,
        normalized_question=record.normalized_question,
    )


def _banked_of(row: AnswerBankModel) -> BankedAnswer:
    """A stored row, read as the domain object it was written from.

    `updated_at` is the row's, not a domain member: the bank answers the
    same question however recently its answer was touched.
    """
    return BankedAnswer(
        id=AnswerId(str(row.id)),
        candidate_id=CandidateId(row.candidate_id),
        question=row.question_text,
        answer=row.answer_text,
        category=_category_of(row),
        field_kind=_field_kind_of(row),
        variants=tuple(row.variants or ()),
        approved_at=row.approved_at,
        evidence_ids=tuple(row.evidence_ids or ()),
        is_preferred=row.is_preferred,
        is_eeo=row.is_eeo,
        company=row.company,
        times_used=row.times_used,
    )


def _category_of(row: AnswerBankModel) -> QuestionCategory:
    return QuestionCategory(row.category)


def _field_kind_of(row: AnswerBankModel) -> FieldKind | None:
    return None if row.question_type == NO_FIELD_KIND else FieldKind(row.question_type)


__all__ = ["SqlAnswerBankRepository"]
