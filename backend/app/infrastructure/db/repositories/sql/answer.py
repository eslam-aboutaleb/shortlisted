"""SQL `ApplicationAnswer` repository.

Answers are keyed by `(application_id, field_id)`: one
field, one row. A re-plan replaces the row rather than
adding a second one, so the review screen shows the
current plan and not its history.
"""

from __future__ import annotations

import uuid
from typing import Any, cast

from sqlalchemy import CursorResult, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.common.ids import ApplicationId, CandidateId
from app.infrastructure.db.mappers.answer import (
    ApplicationAnswerRecord,
    PriorUserAnswerRecord,
)
from app.infrastructure.db.models import (
    Application as ApplicationModel,
)
from app.infrastructure.db.models import (
    ApplicationAnswer as AnswerModel,
)
from app.infrastructure.db.models import (
    Job as JobModel,
)


class SqlAnswerRepository:
    """Postgres-backed `ApplicationAnswer` store."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_for_application(
        self,
        *,
        candidate_id: CandidateId,
        application_id: ApplicationId,
    ) -> tuple[ApplicationAnswerRecord, ...]:
        """Every answer of one application, in field order."""
        rows = (
            (
                await self._session.execute(
                    select(AnswerModel)
                    .where(
                        AnswerModel.candidate_id == str(candidate_id),
                        AnswerModel.application_id == uuid.UUID(str(application_id)),
                    )
                    .order_by(AnswerModel.field_id)
                )
            )
            .scalars()
            .all()
        )
        return tuple(_record_of(row) for row in rows)

    async def list_recent_user_answers_for_company(
        self,
        *,
        candidate_id: CandidateId,
        company_normalized: str,
        limit: int = 50,
    ) -> tuple[PriorUserAnswerRecord, ...]:
        """Return only explicit candidate edits for this candidate and employer."""
        if not company_normalized.strip():
            return ()
        rows = (
            (
                await self._session.execute(
                    select(AnswerModel)
                    .join(ApplicationModel, ApplicationModel.id == AnswerModel.application_id)
                    .join(JobModel, JobModel.id == ApplicationModel.job_id)
                    .where(
                        AnswerModel.candidate_id == str(candidate_id),
                        ApplicationModel.candidate_id == str(candidate_id),
                        JobModel.candidate_id == str(candidate_id),
                        JobModel.company_normalized == company_normalized,
                        AnswerModel.origin == "MANUAL",
                        AnswerModel.edited_by_user.is_(True),
                        AnswerModel.value.is_not(None),
                    )
                    .order_by(ApplicationModel.updated_at.desc(), AnswerModel.updated_at.desc())
                    .limit(max(0, min(limit, 100)))
                )
            )
            .scalars()
            .all()
        )
        return tuple(
            PriorUserAnswerRecord(
                question_text=row.question_text,
                question_type=row.question_type,
                value=row.value,
            )
            for row in rows
            if row.value and row.value.strip()
        )

    async def upsert(self, record: ApplicationAnswerRecord) -> None:
        """Replace every row the field has, with this one."""
        await self._session.execute(
            delete(AnswerModel).where(
                AnswerModel.application_id == uuid.UUID(str(record.application_id)),
                AnswerModel.field_id == record.field_id,
            )
        )
        self._session.add(_model_of(record))

    async def update_value(
        self,
        *,
        answer_id: str,
        candidate_id: CandidateId,
        value: str,
    ) -> bool:
        """Set one answer's value, as the candidate's own edit.

        The candidate scope is in the `WHERE` clause, so a
        foreign id updates zero rows and reports False
        rather than raising.
        """
        result = await self._session.execute(
            update(AnswerModel)
            .where(
                AnswerModel.id == uuid.UUID(answer_id),
                AnswerModel.candidate_id == str(candidate_id),
            )
            .values(
                value=value,
                origin="MANUAL",
                edited_by_user=True,
                needs_user_input=False if value.strip() else AnswerModel.needs_user_input,
            )
            .execution_options(synchronize_session="fetch")
        )
        return bool(cast(CursorResult[Any], result).rowcount == 1)


def _model_of(record: ApplicationAnswerRecord) -> AnswerModel:
    return AnswerModel(
        id=uuid.UUID(record.id),
        candidate_id=record.candidate_id,
        application_id=uuid.UUID(str(record.application_id)),
        question_type=record.question_type,
        question_text=record.question_text,
        normalized_question=record.question_text.lower(),
        field_id=record.field_id,
        value=record.value,
        origin=record.origin,
        confidence=record.confidence,
        needs_user_input=record.needs_user_input,
        edited_by_user=record.edited_by_user,
    )


def _record_of(row: AnswerModel) -> ApplicationAnswerRecord:
    return ApplicationAnswerRecord(
        id=str(row.id),
        candidate_id=row.candidate_id,
        application_id=str(row.application_id),
        field_id=row.field_id,
        question_text=row.question_text,
        question_type=row.question_type,
        value=row.value,
        origin=row.origin,
        confidence=row.confidence,
        needs_user_input=row.needs_user_input,
        edited_by_user=row.edited_by_user,
    )


__all__ = ["SqlAnswerRepository"]
