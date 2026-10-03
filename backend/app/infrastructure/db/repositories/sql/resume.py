"""SQL `ResumeDocument` repository."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select, true, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.candidate.career import ResumeDocument
from app.domain.common.ids import CandidateId, ResumeId
from app.domain.resume.tailoring import ResumeVersionRecord
from app.infrastructure.db.mappers.candidate import (
    resume_to_domain,
    resume_to_model,
    resume_version_to_domain,
    resume_version_to_model,
)
from app.infrastructure.db.models import Resume as ResumeModel
from app.infrastructure.db.models import ResumeVersion as ResumeVersionModel


class SqlResumeRepository:
    """Postgres-backed `ResumeDocument` store."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, resume_id: ResumeId, *, candidate_id: CandidateId) -> ResumeDocument | None:
        row = (
            await self._session.execute(
                select(ResumeModel).where(
                    ResumeModel.id == uuid.UUID(str(resume_id)),
                    ResumeModel.candidate_id == str(candidate_id),
                )
            )
        ).scalar_one_or_none()
        return resume_to_domain(row) if row is not None else None

    async def get_by_hash(
        self, content_hash: str, *, candidate_id: CandidateId
    ) -> ResumeDocument | None:
        row = (
            await self._session.execute(
                select(ResumeModel).where(
                    ResumeModel.content_hash == content_hash,
                    ResumeModel.candidate_id == str(candidate_id),
                )
            )
        ).scalar_one_or_none()
        return resume_to_domain(row) if row is not None else None

    async def get_original(self, *, candidate_id: CandidateId) -> ResumeDocument | None:
        row = (
            await self._session.execute(
                select(ResumeModel).where(
                    ResumeModel.candidate_id == str(candidate_id),
                    ResumeModel.is_original == true(),
                )
            )
        ).scalar_one_or_none()
        return resume_to_domain(row) if row is not None else None

    async def list_for_candidate(self, *, candidate_id: CandidateId) -> tuple[ResumeDocument, ...]:
        """Every resume of a candidate, uploads and derivations alike."""
        rows = (
            (
                await self._session.execute(
                    select(ResumeModel)
                    .where(ResumeModel.candidate_id == str(candidate_id))
                    # A stable order, so the selection screen
                    # and the variant chain are deterministic.
                    .order_by(ResumeModel.created_at, ResumeModel.filename)
                )
            )
            .scalars()
            .all()
        )
        return tuple(resume_to_domain(row) for row in rows)

    async def add(self, document: ResumeDocument) -> ResumeDocument:
        self._session.add(resume_to_model(document))
        return document

    async def add_version(self, version: ResumeVersionRecord) -> ResumeVersionRecord:
        """Record a tailoring version against its resume (§2.4.8)."""
        self._session.add(resume_version_to_model(version))
        return version

    async def list_versions(
        self, *, resume_id: ResumeId, candidate_id: CandidateId
    ) -> tuple[ResumeVersionRecord, ...]:
        """The recorded tailoring versions of one resume, oldest first."""
        rows = (
            (
                await self._session.execute(
                    select(ResumeVersionModel)
                    .where(
                        ResumeVersionModel.resume_id == uuid.UUID(str(resume_id)),
                        ResumeVersionModel.candidate_id == str(candidate_id),
                    )
                    .order_by(ResumeVersionModel.version_number)
                )
            )
            .scalars()
            .all()
        )
        return tuple(resume_version_to_domain(row) for row in rows)

    async def record_pdf_object(
        self,
        version_id: str,
        *,
        candidate_id: CandidateId,
        pdf_object_id: str,
        is_ats_safe: bool,
        validation_report: dict[str, Any],
    ) -> ResumeVersionRecord | None:
        """Attach a rendered PDF to a tailoring version (§2.4.5, §2.4.6).

        Returns the updated record, or `None` when no version of
        this candidate carries the id: a render for another
        candidate's version must not silently succeed.
        """
        row = (
            await self._session.execute(
                update(ResumeVersionModel)
                .where(
                    ResumeVersionModel.id == uuid.UUID(str(version_id)),
                    ResumeVersionModel.candidate_id == str(candidate_id),
                )
                .values(
                    pdf_object_id=pdf_object_id,
                    is_ats_safe=is_ats_safe,
                    validation_report=validation_report,
                )
                .returning(ResumeVersionModel)
            )
        ).scalar_one_or_none()
        return resume_version_to_domain(row) if row is not None else None


__all__ = ["SqlResumeRepository"]
