"""SQL `Job` repository (spec §12, §13).

`(candidate_id, fingerprint)` is the dedup key: the unique
constraint is the authority, and a second insert of the pair
is a `PermanentError`, never a silent duplicate row.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, JobId
from app.domain.common.pagination import Cursor, Page, clamp_page_size
from app.domain.common.text_norm import JobStatus
from app.domain.ports import JobRecord
from app.infrastructure.db.mappers.job import (
    model_to_record,
    record_to_model,
)
from app.infrastructure.db.models import Job as JobModel


class SqlJobRepository:
    """Postgres-backed `Job` store."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def compare_and_set_status(
        self,
        job_id: JobId,
        *,
        candidate_id: CandidateId,
        expected: JobStatus,
        status: JobStatus,
    ) -> JobRecord | None:
        result = await self._session.execute(
            update(JobModel)
            .where(
                JobModel.id == uuid.UUID(str(job_id)),
                JobModel.candidate_id == str(candidate_id),
                JobModel.status == expected.value,
            )
            .values(status=status.value)
            .returning(JobModel)
            .execution_options(populate_existing=True)
        )
        row = result.scalar_one_or_none()
        return model_to_record(row) if row is not None else None

    async def save_listing_details(self, record: JobRecord) -> JobRecord:
        mapped = record_to_model(record)
        fields = (
            "description_text",
            "locations",
            "remote_type",
            "employment_type",
            "seniority",
            "salary_min",
            "salary_max",
            "salary_currency",
            "salary_period",
            "salary_kind",
            "salary_state",
            "salary_raw",
            "salary_data",
            "requirements",
            "preferred_requirements",
            "skills",
            "tags",
            "posted_at",
            "deadline",
            "apply_url",
            "easy_apply",
            "raw_source_data",
        )
        result = await self._session.execute(
            update(JobModel)
            .where(
                JobModel.id == uuid.UUID(str(record.id)),
                JobModel.candidate_id == str(record.candidate_id),
            )
            .values(**{name: getattr(mapped, name) for name in fields})
            .returning(JobModel)
            .execution_options(populate_existing=True)
        )
        row = result.scalar_one_or_none()
        if row is None:
            raise PermanentError("Job not found")
        return model_to_record(row)

    async def get(self, job_id: JobId, *, candidate_id: CandidateId) -> JobRecord | None:
        row = (
            await self._session.execute(
                select(JobModel)
                .where(
                    JobModel.id == uuid.UUID(str(job_id)),
                    JobModel.candidate_id == str(candidate_id),
                )
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        return model_to_record(row) if row is not None else None

    async def get_by_fingerprint(
        self, fingerprint: str, *, candidate_id: CandidateId
    ) -> JobRecord | None:
        row = (
            await self._session.execute(
                select(JobModel).where(
                    JobModel.fingerprint == fingerprint,
                    JobModel.candidate_id == str(candidate_id),
                )
            )
        ).scalar_one_or_none()
        return model_to_record(row) if row is not None else None

    async def add(self, record: JobRecord) -> JobRecord:
        """Insert a new job.

        The flush is here, not at commit, so a duplicate
        `(candidate_id, fingerprint)` surfaces at the
        repository boundary as a `PermanentError` instead
        of poisoning the commit.
        """
        try:
            self._session.add(record_to_model(record))
            await self._session.flush()
        except IntegrityError as exc:
            raise PermanentError(
                "a job with this fingerprint already exists for the candidate",
                details={
                    "candidate_id": str(record.candidate_id),
                    "fingerprint": record.fingerprint,
                },
            ) from exc
        return record

    async def upsert(self, record: JobRecord, *, preserve_status: bool = False) -> JobRecord:
        """Insert or update by fingerprint. Returns the stored record.

        The stored record, not the offered one: a re-discovered
        posting is stored under the id it was first written
        with, so the caller is told which identity the write
        actually landed on. Handing the record back would
        report an id the row does not carry.
        """
        # Only the explicit mapper's assigned columns participate; unset database
        # defaults, embeddings and audit columns must not become null writes.
        mapped = record_to_model(record)
        values = {
            column.name: getattr(mapped, column.name)
            for column in JobModel.__table__.columns
            if column.name in vars(mapped)
        }
        statement = insert(JobModel).values(**values)
        anchored = {"id", "candidate_id", "fingerprint", "discovered_at"}
        if preserve_status:
            anchored.add("status")
        changes = {name: statement.excluded[name] for name in values if name not in anchored}
        changes["updated_at"] = func.now()
        result = await self._session.execute(
            statement.on_conflict_do_update(
                index_elements=["candidate_id", "fingerprint"], set_=changes
            )
            .returning(JobModel)
            .execution_options(populate_existing=True)
        )
        row = result.scalar_one()
        return model_to_record(row)

    async def list_by_status(
        self,
        *,
        candidate_id: CandidateId,
        status: JobStatus,
        source: str | None = None,
        posted_since: datetime | None = None,
        cursor: Cursor | None = None,
        limit: int = 50,
    ) -> Page[JobRecord]:
        return await self.list_for_candidate(
            candidate_id=candidate_id,
            status=status,
            source=source,
            posted_since=posted_since,
            cursor=cursor,
            limit=limit,
        )

    async def list_for_candidate(
        self,
        *,
        candidate_id: CandidateId,
        status: JobStatus | None = None,
        search: str = "",
        remote_type: str | None = None,
        source: str | None = None,
        posted_since: datetime | None = None,
        cursor: Cursor | None = None,
        limit: int = 50,
    ) -> Page[JobRecord]:
        """Jobs of one candidate in a status, newest discovery first.

        The cursor is the `(discovered_at, id)` position of the
        last row of the previous page, so a job discovered between
        two pages cannot shift the window.
        """
        size = clamp_page_size(limit)
        stmt = select(JobModel).where(
            JobModel.candidate_id == str(candidate_id),
        )
        if status is not None:
            stmt = stmt.where(JobModel.status == status.value)
        if search:
            stmt = stmt.where(
                or_(
                    JobModel.title.icontains(search, autoescape=True),
                    JobModel.company.icontains(search, autoescape=True),
                    func.array_to_string(JobModel.locations, " ").icontains(
                        search, autoescape=True
                    ),
                )
            )
        if remote_type:
            stmt = stmt.where(JobModel.remote_type == remote_type)
        if source is not None:
            stmt = stmt.where(JobModel.source == source)
        if posted_since is not None:
            stmt = stmt.where(JobModel.posted_at >= posted_since)
        if cursor is not None:
            stmt = stmt.where(
                or_(
                    JobModel.discovered_at > cursor.created_at,
                    and_(
                        JobModel.discovered_at == cursor.created_at,
                        JobModel.id > uuid.UUID(cursor.entity_id),
                    ),
                )
            )
        stmt = stmt.order_by(JobModel.discovered_at, JobModel.id).limit(size + 1)
        rows = (await self._session.execute(stmt)).scalars().all()
        has_more = len(rows) > size
        page_rows = rows[:size]
        next_cursor: str | None = None
        if has_more and page_rows:
            last = page_rows[-1]
            next_cursor = Cursor(created_at=last.discovered_at, entity_id=str(last.id)).encode()
        return Page(
            items=[model_to_record(row) for row in page_rows],
            next_cursor=next_cursor,
            has_more=has_more,
        )


__all__ = ["SqlJobRepository"]
