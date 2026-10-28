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
    PriorUserAnswerRecord,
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

    async def list_recent_user_answers_for_company(
        self,
        *,
        candidate_id: CandidateId,
        company_normalized: str,
        limit: int = 50,
    ) -> tuple[PriorUserAnswerRecord, ...]:
        """Return candidate-edited answers scoped to their employer."""
        if not company_normalized.strip():
            return ()
        applications = {
            str(row.get("id")): row
            for row in self._session.committed_rows("applications")
            if row.get("candidate_id") == str(candidate_id)
        }
        jobs = {
            str(row["record"].id): row["record"]
            for row in self._session.committed_rows("jobs")
            if row.get("candidate_id") == str(candidate_id) and row.get("record") is not None
        }
        matches: list[tuple[str, dict[str, Any]]] = []
        for row in self._session.committed_rows(self.table):
            application = applications.get(str(row.get("application_id")))
            if (
                application is None
                or row.get("candidate_id") != str(candidate_id)
                or row.get("origin") != "MANUAL"
                or not row.get("edited_by_user")
                or not str(row.get("value") or "").strip()
            ):
                continue
            job = jobs.get(str(application.get("job_id")))
            if job is None or job.company_normalized != company_normalized:
                continue
            matches.append((str(application.get("updated_at", "")), row))
        matches.sort(key=lambda match: match[0], reverse=True)
        return tuple(
            PriorUserAnswerRecord(
                question_text=str(row["question_text"]),
                question_type=str(row["question_type"]),
                value=str(row["value"]),
            )
            for _, row in matches[: max(0, min(limit, 100))]
        )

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
                if value.strip():
                    row["needs_user_input"] = False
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
