"""SQL `ResumeDocument` repository."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import delete, select, true, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.candidate.career import ResumeDocument
from app.domain.common.errors import PermanentError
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

    async def children(
        self, resume_id: ResumeId, *, candidate_id: CandidateId
    ) -> tuple[ResumeDocument, ...]:
        """The derivations whose parent is this resume.

        Scoped by candidate like every read here, and ordered like
        `list_for_candidate`: the derivations of one upload are shown
        next to the upload itself, so the two listings must agree.
        """
        rows = (
            (
                await self._session.execute(
                    select(ResumeModel)
                    .where(
                        ResumeModel.parent_resume_id == uuid.UUID(str(resume_id)),
                        ResumeModel.candidate_id == str(candidate_id),
                    )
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

    async def update(self, document: ResumeDocument) -> ResumeDocument:
        """Replace one resume's stored bytes in place.

        Only the file-derived columns are written. The identity - id,
        candidate, label, kind, parent - is read from the stored row
        and left alone, because a re-uploaded file must stay the same
        resume: the variant chain and the profile's original pointer
        both address it by id, and a replacement that moved them would
        orphan derivations rather than update the document.

        The mutation is applied to the loaded row rather than issued
        as an `UPDATE ... VALUES`, the way `SqlCandidateProfileRepository`
        rewrites a profile, so the caller's transaction owns the write:
        the whole replacement can still be rolled back with the
        storage-object reference accounting that accompanies it.

        The extraction record is cleared as part of the replacement:
        it described a run over bytes that no longer exist, and a
        failure kept past them would be reported against a file that
        never failed.

        A missing row is a `PermanentError` rather than a silent no-op:
        replacing another candidate's resume - or one that was deleted
        in the meantime - cannot succeed, and the caller must hear so.
        """
        row = (
            await self._session.execute(
                select(ResumeModel).where(
                    ResumeModel.id == uuid.UUID(str(document.id)),
                    ResumeModel.candidate_id == str(document.candidate_id),
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise PermanentError(
                f"no resume {document.id!r} for this candidate",
                details={"resume_id": str(document.id)},
            )
        row.filename = document.filename
        row.content_type = document.content_type
        row.content_hash = document.content_hash
        row.storage_object_id = document.storage_object_id
        row.size_bytes = document.size_bytes
        row.text_extracted = document.text
        row.is_scanned = document.is_scanned
        row.page_count = document.page_count
        # The extraction record described a run over the old bytes; new
        # bytes start with nothing to say until their own run finishes.
        row.extraction_error = None
        row.extraction_failed_at = None
        return resume_to_domain(row)

    async def record_extraction_error(
        self,
        resume_id: ResumeId,
        *,
        candidate_id: CandidateId,
        error: str | None,
        failed_at: datetime | None,
    ) -> None:
        """Write, or clear, the last extraction failure of one resume.

        Kept apart from `update`: that method is the file-replacement
        path and deliberately touches only file-derived columns, while
        this one is the extraction path's record of how its last run
        ended. A `None` error clears the record after a success.

        A missing row is a `PermanentError`, as in `update`: recording
        a failure against another candidate's resume - or one deleted
        mid-run - cannot succeed, and the caller must hear so.
        """
        updated_id = (
            await self._session.execute(
                update(ResumeModel)
                .where(
                    ResumeModel.id == uuid.UUID(str(resume_id)),
                    ResumeModel.candidate_id == str(candidate_id),
                )
                .values(extraction_error=error, extraction_failed_at=failed_at)
                .returning(ResumeModel.id)
            )
        ).scalar_one_or_none()
        if updated_id is None:
            raise PermanentError(
                f"no resume {resume_id!r} for this candidate",
                details={"resume_id": str(resume_id)},
            )

    async def delete(self, resume_id: ResumeId, *, candidate_id: CandidateId) -> bool:
        """Drop one of the candidate's resumes, and report whether a row went.

        The candidate scope sits in the `WHERE` like every other method
        here, so an id belonging to someone else deletes nothing and
        reads as absent. `RETURNING` the removed id rather than a
        rowcount keeps the answer the one the database gave back.
        """
        deleted = (
            await self._session.execute(
                delete(ResumeModel)
                .where(
                    ResumeModel.id == uuid.UUID(str(resume_id)),
                    ResumeModel.candidate_id == str(candidate_id),
                )
                .returning(ResumeModel.id)
            )
        ).scalar_one_or_none()
        return deleted is not None

    async def exists_by_storage_object(
        self, storage_object_id: str, *, candidate_id: CandidateId
    ) -> bool:
        """Whether any resume of this candidate still points at these bytes.

        The question is answered with a `LIMIT 1` over an indexed pair,
        never by listing the candidate's resumes: the rows carry the
        extracted text, and hydrating documents only to ask which object
        they point at would read the widest column on every one of them
        to answer a question that needs the id.
        """
        found = (
            await self._session.execute(
                select(ResumeModel.id)
                .where(
                    ResumeModel.candidate_id == str(candidate_id),
                    ResumeModel.storage_object_id == storage_object_id,
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        return found is not None


__all__ = ["SqlResumeRepository"]
