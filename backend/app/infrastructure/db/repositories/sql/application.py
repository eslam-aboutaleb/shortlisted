"""SQL `Application` repository.

`(candidate_id, idempotency_key)` is the dedup key and
`submission_token` is the double-submit guard: both are
enforced by the database, not by code that can be raced.
The compare-and-set is the one write that changes a status
outside the state machine, because it is the only place the
token can be checked atomically with the write.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import CursorResult, DateTime, and_, case, func, literal, or_, select, update
from sqlalchemy import cast as sql_cast
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.application.listing import ATTENTION_STATUSES
from app.domain.common.errors import PermanentError
from app.domain.common.ids import ApplicationId, CandidateId, JobId
from app.domain.common.pagination import Cursor, Page, clamp_page_size
from app.domain.ports import (
    ApplicationRecord,
    ApplicationStatus,
)
from app.infrastructure.db.mappers.application import (
    application_to_domain,
    application_to_model,
)
from app.infrastructure.db.models import Application as ApplicationModel
from app.infrastructure.db.models import Job as JobModel


def _captured_at(confirmation: Mapping[str, Any] | None) -> datetime | None:
    """When the vendor's confirmation was captured, as the evidence says.

    Read out of the payload rather than from the clock, so `submitted_at`
    answers "when was this sent?" instead of "when did this row happen to
    be written?". A payload without an unambiguous timestamp leaves the
    column NULL: an invented instant is worse than an honest gap.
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


class SqlApplicationRepository:
    """Postgres-backed `ApplicationRecord` store."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def has_confirmed_submission(self, *, candidate_id: CandidateId, job_id: JobId) -> bool:
        rows = await self._session.stream_scalars(
            select(ApplicationModel.confirmation_evidence).where(
                ApplicationModel.candidate_id == str(candidate_id),
                ApplicationModel.job_id == uuid.UUID(str(job_id)),
                ApplicationModel.status == "SUBMITTED",
            )
        )
        try:
            async for evidence in rows:
                if _captured_at(evidence) is not None:
                    return True
            return False
        finally:
            await rows.close()

    async def get(
        self, application_id: ApplicationId, *, candidate_id: CandidateId
    ) -> ApplicationRecord | None:
        row = (
            await self._session.execute(
                select(ApplicationModel).where(
                    ApplicationModel.id == uuid.UUID(str(application_id)),
                    ApplicationModel.candidate_id == str(candidate_id),
                )
            )
        ).scalar_one_or_none()
        return application_to_domain(row) if row is not None else None

    async def get_by_id(self, application_id: ApplicationId) -> ApplicationRecord | None:
        row = (
            await self._session.execute(
                select(ApplicationModel).where(
                    ApplicationModel.id == uuid.UUID(str(application_id))
                )
            )
        ).scalar_one_or_none()
        return application_to_domain(row) if row is not None else None

    async def get_by_idempotency_key(
        self, *, candidate_id: CandidateId, idempotency_key: str
    ) -> ApplicationRecord | None:
        """The application a dedup key already produced, if any.

        On `ApplicationRepository` so the replay path is a port call
        rather than a repository downcast: a retried POST returns the
        application the first attempt created instead of planning a
        second one (spec §45).
        """
        row = (
            await self._session.execute(
                select(ApplicationModel).where(
                    ApplicationModel.candidate_id == str(candidate_id),
                    ApplicationModel.idempotency_key == idempotency_key,
                )
            )
        ).scalar_one_or_none()
        return application_to_domain(row) if row is not None else None

    async def create(self, record: ApplicationRecord) -> ApplicationRecord:
        """Insert a new application, or refuse the duplicate dedup key.

        The flush is what makes the unique constraint answerable here rather
        than at commit: `(candidate_id, idempotency_key)` is the dedup key, so
        a replayed prepare is a typed `PermanentError` instead of a 500 from an
        IntegrityError nobody translated. This matches the in-memory
        repository's contract exactly.
        """
        self._session.add(application_to_model(record))
        try:
            await self._session.flush()
        except IntegrityError as error:
            raise _duplicate(record) from error
        return record

    async def update(self, record: ApplicationRecord) -> ApplicationRecord:
        row = await self._session.get(ApplicationModel, uuid.UUID(str(record.id)))
        if row is None:
            raise PermanentError(
                "the application does not exist",
                details={"application_id": str(record.id)},
            )
        row.status = record.status.value
        row.mode = record.mode.value
        row.attempt = record.attempt
        row.blocked_reason = record.blocked_reason
        row.plan_snapshot = dict(record.plan_snapshot) if record.plan_snapshot else None
        # Flushed here, not at commit: the submission
        # controller's compare-and-set reads the status
        # this write changes, in the same transaction,
        # and an unflushed ORM change is invisible to
        # the SQL that guards the double submit.
        await self._session.flush()
        return record

    async def compare_and_set_submitted(
        self,
        application_id: ApplicationId,
        *,
        expected_status: ApplicationStatus,
        submission_token: str,
        confirmation: Mapping[str, Any] | None = None,
    ) -> bool:
        """Move one application to `SUBMITTED`, or report that another actor won.

        The `WHERE` clause is the guard: the status must still
        be the expected one *and* the token must match, so a
        second submit - concurrent or replayed - updates zero
        rows and returns False. The confirmation evidence is
        written in the same statement, so `SUBMITTED` can
        never exist without its proof.

        `submitted_at` is the confirmation's own `captured_at`, not
        the moment this statement ran: the audit question is when the
        application was sent, and a write-time clock would answer a
        different one. No wall-clock read happens
        here at all, so a row is never stamped with a time this
        process invented.
        """
        captured_at = _captured_at(confirmation)
        result = await self._session.execute(
            update(ApplicationModel)
            .where(
                ApplicationModel.id == uuid.UUID(str(application_id)),
                ApplicationModel.status == expected_status.value,
                ApplicationModel.submission_token == submission_token,
            )
            .values(
                status=ApplicationStatus.SUBMITTED.value,
                submitted_at=captured_at,
                status_changed_at=captured_at,
                confirmation_reference=(
                    str(confirmation.get("url", "")) if confirmation is not None else None
                ),
                confirmation_evidence=(dict(confirmation) if confirmation is not None else None),
            )
            .execution_options(synchronize_session="fetch")
        )
        return bool(cast(CursorResult[Any], result).rowcount == 1)

    async def append_attempt(self, application_id: ApplicationId, *, reason: str) -> int:
        """Count one more attempt, recording why it happened."""
        row = await self._session.get(ApplicationModel, uuid.UUID(str(application_id)))
        if row is None:
            raise PermanentError(
                "the application does not exist",
                details={"application_id": str(application_id)},
            )
        row.attempt = row.attempt + 1
        row.error = reason
        return row.attempt

    async def record_failure_evidence(
        self,
        application_id: ApplicationId,
        *,
        evidence: Mapping[str, Any],
        error: str,
    ) -> None:
        """Write a failed submission's artefacts onto its row (spec §44).

        One statement, and no status in it: the machine already moved
        the application to `FAILED`, and this records what the page
        looked like when that happened. A row that is gone is not an
        error - the application was deleted, and there is nothing left
        to explain.
        """
        await self._session.execute(
            update(ApplicationModel)
            .where(ApplicationModel.id == uuid.UUID(str(application_id)))
            .values(failure_evidence=dict(evidence), error=error)
            .execution_options(synchronize_session="fetch")
        )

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
        evidence = ApplicationModel.confirmation_evidence
        captured = evidence["captured_at"].astext
        # PostgreSQL validates legacy JSON before casting it. A corrupt receipt
        # sorts as unknown rather than crashing or acquiring a made-up date.
        confirmed_time = case(
            (
                and_(
                    ApplicationModel.status == "SUBMITTED",
                    evidence["text"].astext != "",
                    evidence["url"].astext != "",
                    captured.op("~")(r"(Z|[+-][0-9]{2}:[0-9]{2})$"),
                    func.pg_input_is_valid(captured, literal("timestamp with time zone")),
                ),
                sql_cast(captured, DateTime(timezone=True)),
            ),
            else_=None,
        )
        stage = case(
            (
                and_(ApplicationModel.status == "SUBMITTED", confirmed_time.is_(None)),
                "SUBMISSION_UNCERTAIN",
            ),
            else_=ApplicationModel.status,
        )
        priority = (
            case((stage.in_(ATTENTION_STATUSES), 0), else_=1) if sort == "attention" else literal(0)
        )
        moment = (
            func.coalesce(confirmed_time, datetime(1970, 1, 1, tzinfo=UTC))
            if sort == "submitted"
            else ApplicationModel.created_at
            if sort == "created"
            else func.greatest(ApplicationModel.updated_at, ApplicationModel.status_changed_at)
        )
        stmt = (
            select(ApplicationModel, JobModel.title, JobModel.company, priority, moment)
            .outerjoin(
                JobModel,
                and_(
                    JobModel.id == ApplicationModel.job_id,
                    JobModel.candidate_id == ApplicationModel.candidate_id,
                ),
            )
            .where(ApplicationModel.candidate_id == str(candidate_id))
        )
        if status is not None:
            stmt = stmt.where(
                (stage if sort != "created" else ApplicationModel.status) == status.value
            )
        if company:
            stmt = stmt.where(func.lower(JobModel.company) == company.strip().lower())
        if job_id is not None:
            try:
                job_uuid = uuid.UUID(str(job_id))
            except ValueError:
                return Page(items=[], has_more=False, next_cursor=None)
            stmt = stmt.where(ApplicationModel.job_id == job_uuid)
        if cursor is not None:
            if sort == "created":
                rank, entity = 0, cursor.entity_id
            else:
                try:
                    order, rank_text, entity = cursor.entity_id.split(":", 2)
                    rank = int(rank_text)
                    if order != sort:
                        raise ValueError("different ordering")
                except ValueError as exc:
                    raise PermanentError(
                        "The application cursor belongs to another sort order."
                    ) from exc
            try:
                entity_uuid = uuid.UUID(entity)
            except ValueError as exc:
                raise PermanentError("Invalid application cursor.") from exc
            stmt = stmt.where(
                or_(
                    priority > rank,
                    and_(
                        priority == rank,
                        or_(
                            moment < cursor.created_at,
                            and_(moment == cursor.created_at, ApplicationModel.id < entity_uuid),
                        ),
                    ),
                )
            )
        stmt = stmt.order_by(priority.asc(), moment.desc(), ApplicationModel.id.desc()).limit(
            size + 1
        )
        rows = (await self._session.execute(stmt)).all()
        has_more = len(rows) > size
        page_rows = rows[:size]
        next_cursor = None
        if has_more and page_rows:
            last, _title, _company, rank, timestamp = page_rows[-1]
            entity = str(last.id) if sort == "created" else f"{sort}:{rank}:{last.id}"
            next_cursor = Cursor(created_at=timestamp, entity_id=entity).encode()
        return Page(
            items=[
                replace(application_to_domain(row), job_title=title, company=company)
                for row, title, company, _rank, _time in page_rows
            ],
            next_cursor=next_cursor,
            has_more=has_more,
        )


def _duplicate(record: ApplicationRecord) -> PermanentError:
    """The refusal a duplicate `(candidate_id, idempotency_key)` produces."""
    return PermanentError(
        "an application with this idempotency key already exists",
        details={
            "candidate_id": str(record.candidate_id),
            "idempotency_key": record.idempotency_key,
        },
    )


__all__ = ["SqlApplicationRepository"]
