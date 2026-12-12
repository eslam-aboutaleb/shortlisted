"""In-memory `Application` store — the unit-test double.

Same semantics as the SQL repository: the dedup key is
`(candidate_id, idempotency_key)`, a duplicate `create`
is a `PermanentError`, the compare-and-set updates zero
rows when the status or the token does not match, and
`list_by_status` orders by `(created_at, id)` so the
cursor means the same thing in both implementations.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from app.domain.application.listing import ATTENTION_STATUSES, confirmation_time, display_stage
from app.domain.common.errors import PermanentError
from app.domain.common.ids import ApplicationId, CandidateId, JobId
from app.domain.common.pagination import Cursor, Page, clamp_page_size
from app.domain.ports import (
    ApplicationRecord,
    ApplicationStatus,
    OperationMode,
)
from app.infrastructure.db.repositories.in_memory._base import MemoryRepository


class InMemoryApplicationRepository(MemoryRepository):
    """In-memory `ApplicationRecord` store over the shared `MemorySession`."""

    table = "applications"

    async def has_confirmed_submission(self, *, candidate_id: CandidateId, job_id: JobId) -> bool:
        rows = await self._all(candidate_id=str(candidate_id), job_id=str(job_id))
        return any(
            row.get("status") == "SUBMITTED"
            and confirmation_time(row.get("confirmation_evidence")) is not None
            for row in rows
        )

    async def get(
        self, application_id: ApplicationId, *, candidate_id: CandidateId
    ) -> ApplicationRecord | None:
        row = await self._find(id=str(application_id), candidate_id=str(candidate_id))
        return _record_of(row)

    async def get_by_id(self, application_id: ApplicationId) -> ApplicationRecord | None:
        row = await self._find(id=str(application_id))
        return _record_of(row)

    async def get_by_idempotency_key(
        self, *, candidate_id: CandidateId, idempotency_key: str
    ) -> ApplicationRecord | None:
        """The application a dedup key already produced, if any.

        Mirrors the SQL repository's method of the same name, including the
        staged rows: a prepare that has not committed yet still occupies the
        dedup key within its own transaction. On `ApplicationRepository` so
        the replay path is a port call rather than a downcast (spec §45).
        """
        match = {
            "candidate_id": str(candidate_id),
            "idempotency_key": idempotency_key,
        }
        row = await self._find(**match)
        if row is None:
            row = _first_staged(self._session, self.table, match)
        return _record_of(row)

    async def create(self, record: ApplicationRecord) -> ApplicationRecord:
        """Insert a new application; a duplicate dedup key is rejected.

        Both committed and staged rows are checked: two creates
        of the same idempotency key inside one transaction must
        not both land at commit.
        """
        match = {
            "candidate_id": str(record.candidate_id),
            "idempotency_key": record.idempotency_key,
        }
        if await self._find(**match) is not None or self._staged(match):
            raise _duplicate(record)
        self._session.stage(self.table, _to_row(record))
        return record

    async def update(self, record: ApplicationRecord) -> ApplicationRecord:
        match = {"id": str(record.id)}
        if await self._find(**match) is None:
            raise PermanentError(
                "the application does not exist",
                details={"application_id": str(record.id)},
            )
        await self._replace(match, {**(await self._find(**match) or {}), **_to_row(record)})
        return record

    async def compare_and_set_submitted(
        self,
        application_id: ApplicationId,
        *,
        expected_status: ApplicationStatus,
        submission_token: str,
        confirmation: Mapping[str, Any] | None = None,
    ) -> bool:
        """The double-submit guard, over committed rows.

        The status must still be the expected one *and* the
        token must match; anything else updates zero rows.

        `submitted_at` is the confirmation's own `captured_at`
        rather than a clock read, exactly as the SQL repository
        does it, so a test over this double sees the same values a
        test against Postgres does.
        """
        row = await self._find(id=str(application_id))
        if row is None:
            return False
        if (
            row.get("status") != expected_status.value
            or row.get("submission_token") != submission_token
        ):
            return False
        captured_at = _captured_at(confirmation)
        won = dict(row)
        won["status"] = ApplicationStatus.SUBMITTED.value
        won["submitted_at"] = captured_at
        won["status_changed_at"] = captured_at
        if confirmation is not None:
            won["confirmation_reference"] = str(confirmation.get("url", ""))
            won["confirmation_evidence"] = dict(confirmation)
        await self._replace({"id": str(application_id)}, won)
        return True

    async def append_attempt(self, application_id: ApplicationId, *, reason: str) -> int:
        row = await self._find(id=str(application_id))
        if row is None:
            raise PermanentError(
                "the application does not exist",
                details={"application_id": str(application_id)},
            )
        attempt = int(row.get("attempt", 1)) + 1
        updated = dict(row)
        updated["attempt"] = attempt
        updated["error"] = reason
        await self._replace({"id": str(application_id)}, updated)
        return attempt

    async def record_failure_evidence(
        self,
        application_id: ApplicationId,
        *,
        evidence: Mapping[str, Any],
        error: str,
    ) -> None:
        """Write a failed submission's artefacts onto its row (spec §44)."""
        row = await self._find(id=str(application_id))
        if row is None:
            return
        updated = dict(row)
        updated["failure_evidence"] = dict(evidence)
        updated["error"] = error
        await self._replace({"id": str(application_id)}, updated)

    async def list_by_status(
        self,
        *,
        candidate_id: CandidateId,
        status: ApplicationStatus | None = None,
        cursor: Cursor | None = None,
        limit: int = 50,
        sort: str = "created",
        job_id: JobId | None = None,
        company: str | None = None,
    ) -> Page[ApplicationRecord]:
        size = clamp_page_size(limit)
        jobs = {
            str(row["id"]): row.get("record")
            for row in self._session.committed_rows("jobs")
            if row.get("candidate_id") == str(candidate_id)
        }

        def key(row: dict[str, Any]) -> tuple[int, datetime, str]:
            record = _record_of(row)
            assert record is not None
            rank = (
                int(
                    display_stage(record.status.value, record.submitted_at)
                    not in ATTENTION_STATUSES
                )
                if sort == "attention"
                else 0
            )
            moment = (
                (record.submitted_at or datetime(1970, 1, 1, tzinfo=UTC))
                if sort == "submitted"
                else (
                    record.created_at
                    if sort == "created"
                    else max(record.updated_at, record.status_changed_at or record.updated_at)
                )
            )
            return (-rank, moment, str(record.id))

        rows = [
            row
            for row in self._session.committed_rows(self.table)
            if row.get("candidate_id") == str(candidate_id)
            and (
                status is None
                or (
                    display_stage(
                        str(row.get("status")), confirmation_time(row.get("confirmation_evidence"))
                    )
                    if sort != "created"
                    else row.get("status")
                )
                == status.value
            )
            and (
                not company
                or str(getattr(jobs.get(str(row.get("job_id"))), "company", "")).strip().casefold()
                == company.strip().casefold()
            )
            and (job_id is None or str(row.get("job_id")) == str(job_id))
        ]
        rows.sort(key=key, reverse=True)
        if cursor is not None:
            rank, entity = 0, cursor.entity_id
            if sort != "created":
                try:
                    order, text_rank, entity = entity.split(":", 2)
                    rank = int(text_rank)
                    if order != sort:
                        raise ValueError("different ordering")
                except ValueError as exc:
                    raise PermanentError(
                        "The application cursor belongs to another sort order."
                    ) from exc
            rows = [row for row in rows if key(row) < (-rank, cursor.created_at, entity)]
        page_rows = rows[:size]
        has_more = len(rows) > size
        next_cursor = None
        if has_more and page_rows:
            neg_rank, moment, entity = key(page_rows[-1])
            next_cursor = Cursor(
                created_at=moment,
                entity_id=entity if sort == "created" else f"{sort}:{-neg_rank}:{entity}",
            ).encode()

        from dataclasses import replace

        items = []
        for row in page_rows:
            record = _record_of(row)
            if record is not None:
                job = jobs.get(str(record.job_id))
                items.append(
                    replace(
                        record,
                        job_title=getattr(job, "title", None),
                        company=getattr(job, "company", None),
                    )
                )
        return Page(items=items, next_cursor=next_cursor, has_more=has_more)

    def _staged(self, match: dict[str, Any]) -> bool:
        return _first_staged(self._session, self.table, match) is not None


def _first_staged(session: Any, table: str, match: dict[str, Any]) -> dict[str, Any] | None:
    """The first staged row matching every key/value in `match`, or None."""
    return next(
        (
            row
            for row in session.pending.get(table, [])
            if all(row.get(key) == value for key, value in match.items())
        ),
        None,
    )


def _to_row(record: ApplicationRecord) -> dict[str, Any]:
    return {
        "id": str(record.id),
        "candidate_id": str(record.candidate_id),
        "job_id": str(record.job_id),
        "status": record.status.value,
        "mode": record.mode.value,
        "idempotency_key": record.idempotency_key,
        "attempt": record.attempt,
        "submission_token": record.submission_token,
        "created_at": record.created_at,
        "updated_at": record.updated_at,
        "blocked_reason": record.blocked_reason,
        "submitted_at": record.submitted_at,
        "confirmation_evidence": record.confirmation_evidence,
        "confirmation_reference": record.confirmation_ref,
        "status_changed_at": record.status_changed_at,
        "plan_snapshot": dict(record.plan_snapshot) if record.plan_snapshot else None,
    }


def _record_of(row: dict[str, Any] | None) -> ApplicationRecord | None:
    if row is None:
        return None
    return ApplicationRecord(
        id=ApplicationId(str(row["id"])),
        candidate_id=CandidateId(str(row["candidate_id"])),
        job_id=row["job_id"],
        status=ApplicationStatus(row["status"]),
        mode=OperationMode(row["mode"]),
        idempotency_key=str(row["idempotency_key"]),
        attempt=int(row.get("attempt", 1)),
        submission_token=str(row["submission_token"]),
        created_at=_as_datetime(row.get("created_at")),
        updated_at=_as_datetime(row.get("updated_at")),
        blocked_reason=row.get("blocked_reason"),
        submitted_at=confirmation_time(row.get("confirmation_evidence"))
        if row["status"] == "SUBMITTED"
        else None,
        confirmation_ref=row.get("confirmation_reference"),
        confirmation_evidence=row.get("confirmation_evidence"),
        status_changed_at=row.get("status_changed_at"),
        plan_snapshot=row.get("plan_snapshot"),
    )


def _as_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))


def _captured_at(confirmation: Mapping[str, Any] | None) -> datetime | None:
    """When the vendor's confirmation was captured, as the evidence says.

    Same rule as the SQL repository: the payload's own timestamp, never
    a clock read, and NULL rather than a guess when the payload has no
    unambiguous one.
    """
    if confirmation is None:
        return None
    captured = confirmation.get("captured_at")
    if not isinstance(captured, str):
        return None
    try:
        moment = datetime.fromisoformat(captured)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def _duplicate(record: ApplicationRecord) -> PermanentError:
    return PermanentError(
        "an application with this idempotency key already exists",
        details={
            "candidate_id": str(record.candidate_id),
            "idempotency_key": record.idempotency_key,
        },
    )


__all__ = ["InMemoryApplicationRepository"]
