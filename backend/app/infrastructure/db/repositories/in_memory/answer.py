"""In-memory `ApplicationAnswer` store — the unit-test double.

Same semantics as the SQL repository: one row per
`(application_id, field_id)`, a re-plan replaces it,
and an edit is scoped to the candidate so a foreign
id updates nothing.
"""

from __future__ import annotations

from typing import Any

from app.domain.common.ids import ApplicationId, CandidateId
from app.infrastructure.db.mappers.answer import (
    ApplicationAnswerRecord,
)
from app.infrastructure.db.repositories.in_memory._base import (
    MemoryRepository,
)


class InMemoryAnswerRepository(MemoryRepository):
    """In-memory `ApplicationAnswer` store over the shared `MemorySession`."""

    table = "application_answers"

    async def list_for_application(
        self,
        *,
        candidate_id: CandidateId,
        application_id: ApplicationId,
    ) -> tuple[ApplicationAnswerRecord, ...]:
        rows = await self._all(
            candidate_id=str(candidate_id),
            application_id=str(application_id),
        )
        rows.sort(key=lambda row: str(row.get("field_id", "")))
        return tuple(_record_of(row) for row in rows)

    async def upsert(self, record: ApplicationAnswerRecord) -> None:
        """Replace every row the field has, with this one.

        Written straight to the committed rows, like every
        other in-memory update: the change is visible to
        the rest of the same request, which is what the
        answer endpoints' read-after-write depends on.
        """
        rows = self._session.committed.setdefault(self.table, [])
        rows[:] = [
            row
            for row in rows
            if not (
                row.get("application_id") == str(record.application_id)
                and row.get("field_id") == record.field_id
            )
        ]
        rows.append(_row_of(record))

    async def update_value(
        self,
        *,
        answer_id: str,
        candidate_id: CandidateId,
        value: str,
    ) -> bool:
        """Set one answer's value, as the candidate's own edit."""
        rows = self._session.committed.setdefault(self.table, [])
        for row in rows:
            if row.get("id") == answer_id and row.get("candidate_id") == str(candidate_id):
                row["value"] = value
                row["origin"] = "MANUAL"
                row["edited_by_user"] = True
                return True
        return False


def _row_of(record: ApplicationAnswerRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "candidate_id": record.candidate_id,
        "application_id": str(record.application_id),
        "question_type": record.question_type,
        "question_text": record.question_text,
        "normalized_question": record.question_text.lower(),
        "field_id": record.field_id,
        "value": record.value,
        "origin": record.origin,
        "confidence": record.confidence,
        "needs_user_input": record.needs_user_input,
        "edited_by_user": record.edited_by_user,
    }


def _record_of(row: dict[str, Any]) -> ApplicationAnswerRecord:
    return ApplicationAnswerRecord(
        id=str(row["id"]),
        candidate_id=str(row["candidate_id"]),
        application_id=str(row["application_id"]),
        field_id=str(row["field_id"]),
        question_text=str(row["question_text"]),
        question_type=str(row["question_type"]),
        value=row.get("value"),
        origin=str(row.get("origin", "UNKNOWN")),
        confidence=row.get("confidence"),
        needs_user_input=bool(row.get("needs_user_input", False)),
        edited_by_user=bool(row.get("edited_by_user", False)),
    )


__all__ = ["InMemoryAnswerRepository"]
