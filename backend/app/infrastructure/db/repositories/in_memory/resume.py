"""In-memory `ResumeDocument` store."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from app.domain.candidate.career import ResumeDocument
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, ResumeId
from app.domain.resume.resume import ResumeKind
from app.domain.resume.tailoring import (
    ResumeVersionRecord,
    operation_from_dict,
    operation_to_dict,
)
from app.infrastructure.db.repositories.in_memory._base import MemoryRepository

#: The `resume_versions` table, persisted through the
#: same session as the resumes themselves: there is no
#: separate version repository, so the resume store
#: owns the version rows too.
VERSIONS_TABLE = "resume_versions"


class InMemoryResumeRepository(MemoryRepository):
    table = "resumes"

    async def get(self, resume_id: ResumeId, *, candidate_id: CandidateId) -> ResumeDocument | None:
        row = await self._find(id=str(resume_id), candidate_id=str(candidate_id))
        return _to_domain(row) if row else None

    async def get_by_hash(
        self, content_hash: str, *, candidate_id: CandidateId
    ) -> ResumeDocument | None:
        row = await self._find(content_hash=content_hash, candidate_id=str(candidate_id))
        return _to_domain(row) if row else None

    async def get_original(self, *, candidate_id: CandidateId) -> ResumeDocument | None:
        row = await self._find(candidate_id=str(candidate_id), is_original=True)
        return _to_domain(row) if row else None

    async def list_for_candidate(self, *, candidate_id: CandidateId) -> tuple[ResumeDocument, ...]:
        """Every resume of a candidate, uploads and derivations alike."""
        rows = await self._all(candidate_id=str(candidate_id))
        return tuple(_to_domain(row) for row in rows)

    async def children(
        self, resume_id: ResumeId, *, candidate_id: CandidateId
    ) -> tuple[ResumeDocument, ...]:
        """The derivations whose parent is this resume.

        Candidate-scoped like `list_for_candidate`: a chain is only
        visible to the candidate who owns every row in it, so the
        parsing of one upload's derivations cannot reach across into
        somebody else's data.
        """
        rows = [
            row
            for row in self._session.committed_rows(self.table)
            if row.get("parent_resume_id") == str(resume_id)
            and row.get("candidate_id") == str(candidate_id)
        ]
        return tuple(_to_domain(row) for row in rows)

    async def add(self, document: ResumeDocument) -> ResumeDocument:
        self._session.stage(self.table, _to_row(document))
        return document

    async def add_version(self, version: ResumeVersionRecord) -> ResumeVersionRecord:
        """Record a tailoring version against its resume (§2.4.8)."""
        self._session.stage(VERSIONS_TABLE, _version_to_row(version))
        return version

    async def list_versions(
        self, *, resume_id: ResumeId, candidate_id: CandidateId
    ) -> tuple[ResumeVersionRecord, ...]:
        """The recorded tailoring versions of one resume, oldest first."""
        rows = [
            row
            for row in self._session.committed_rows(VERSIONS_TABLE)
            if row.get("resume_id") == str(resume_id)
            and row.get("candidate_id") == str(candidate_id)
        ]
        return tuple(_version_from_row(row) for row in rows)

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
        for row in self._session.committed_rows(VERSIONS_TABLE):
            if row.get("id") == version_id and row.get("candidate_id") == str(candidate_id):
                row["pdf_object_id"] = pdf_object_id
                row["is_ats_safe"] = is_ats_safe
                row["validation_report"] = validation_report
                return _version_from_row(row)
        return None

    async def update(self, document: ResumeDocument) -> ResumeDocument:
        """Replace one resume's stored bytes in place.

        Only the file-derived keys move. The identity - id, candidate,
        label, kind, parent - is read from the stored row and left
        alone, because a re-uploaded file must stay the same resume:
        the variant chain and the profile's original pointer both
        address it by id, and a replacement that moved them would
        orphan derivations rather than update the document.

        The row is rewritten where it lies rather than staged, so the
        write is observable to the next read in the same unit of work
        the way a committed column is. This matches the SQL store,
        where the caller's transaction owns the commit.
        """
        row = await self._find(id=str(document.id), candidate_id=str(document.candidate_id))
        if row is None:
            raise PermanentError(
                f"no resume {document.id!r} for this candidate",
                details={"resume_id": str(document.id)},
            )
        row["filename"] = document.filename
        row["content_type"] = document.content_type
        row["content_hash"] = document.content_hash
        row["storage_object_id"] = document.storage_object_id
        row["size_bytes"] = document.size_bytes
        row["text"] = document.text
        row["is_scanned"] = document.is_scanned
        row["page_count"] = document.page_count
        # The extraction record described the old bytes; new bytes
        # start with nothing to say until their own run finishes.
        row["extraction_error"] = None
        row["extraction_failed_at"] = None
        return _to_domain(row)

    async def record_extraction_error(
        self,
        resume_id: ResumeId,
        *,
        candidate_id: CandidateId,
        error: str | None,
        failed_at: datetime | None,
    ) -> None:
        """Write, or clear, the last extraction failure of one resume.

        The same contract as the SQL store: a missing row raises
        rather than recording nothing, and a `None` error clears the
        record after a successful extraction.
        """
        row = await self._find(id=str(resume_id), candidate_id=str(candidate_id))
        if row is None:
            raise PermanentError(
                f"no resume {resume_id!r} for this candidate",
                details={"resume_id": str(resume_id)},
            )
        row["extraction_error"] = error
        row["extraction_failed_at"] = failed_at

    async def delete(self, resume_id: ResumeId, *, candidate_id: CandidateId) -> bool:
        """Remove one of the candidate's resumes, and report whether a row went.

        The row is dropped from the committed list in place, the way
        `record_pdf_object` rewrites a committed row: a
        `list_for_candidate` later in the same unit of work must no
        longer see the deleted resume, because the storage-object
        reference accounting for the deletion decides what may be
        freed by counting the rows that survive it.
        """
        rows = self._session.committed.setdefault(self.table, [])
        for index, row in enumerate(rows):
            if row.get("id") == str(resume_id) and row.get("candidate_id") == str(candidate_id):
                rows.pop(index)
                return True
        return False

    async def exists_by_storage_object(
        self, storage_object_id: str, *, candidate_id: CandidateId
    ) -> bool:
        """Whether any resume of this candidate still points at these bytes.

        The rows are matched on their stored columns and never hydrated,
        so a CV's extracted text is not rebuilt just to answer which
        object its row names - the same reason the SQL store asks with a
        `LIMIT 1` rather than a list.
        """
        rows = await self._all(candidate_id=str(candidate_id))
        return any(row.get("storage_object_id") == storage_object_id for row in rows)


def _to_row(document: ResumeDocument) -> dict[str, Any]:
    return {
        "id": str(document.id),
        "candidate_id": str(document.candidate_id),
        "filename": document.filename,
        "content_type": document.content_type,
        "content_hash": document.content_hash,
        "storage_object_id": document.storage_object_id,
        "size_bytes": document.size_bytes,
        "text": document.text,
        "label": document.label,
        "kind": document.kind.name,
        "parent_resume_id": document.parent_resume_id,
        "is_original": document.is_original,
        "is_scanned": document.is_scanned,
        "page_count": document.page_count,
        "extraction_error": document.extraction_error,
        "extraction_failed_at": document.extraction_failed_at,
    }


def _to_domain(row: dict[str, Any]) -> ResumeDocument:
    from datetime import UTC, datetime

    return ResumeDocument(
        id=ResumeId(row["id"]),
        candidate_id=CandidateId(row["candidate_id"]),
        filename=row["filename"],
        content_type=row["content_type"],
        content_hash=row["content_hash"],
        storage_object_id=row["storage_object_id"],
        size_bytes=row["size_bytes"],
        text=row["text"],
        label=row.get("label", ""),
        kind=ResumeKind[row.get("kind", "ORIGINAL")],
        parent_resume_id=row.get("parent_resume_id"),
        is_scanned=row["is_scanned"],
        page_count=row.get("page_count"),
        uploaded_at=datetime.now(UTC),
        extraction_error=row.get("extraction_error"),
        extraction_failed_at=row.get("extraction_failed_at"),
    )


def _version_to_row(version: ResumeVersionRecord) -> dict[str, Any]:
    return {
        "id": version.id,
        "candidate_id": str(version.candidate_id),
        "resume_id": str(version.resume_id),
        "parent_version_id": version.parent_version_id,
        "version_number": version.version_number,
        "tailored_text": version.tailored_text,
        "operations": [operation_to_dict(operation) for operation in version.operations],
        "tailoring_rationale": version.tailoring_rationale,
        "pdf_object_id": version.pdf_object_id,
        "prompt_version": version.prompt_version,
        "is_ats_safe": version.is_ats_safe,
        "validation_report": version.validation_report,
    }


def _version_from_row(row: dict[str, Any]) -> ResumeVersionRecord:
    return ResumeVersionRecord(
        id=str(row["id"]),
        candidate_id=CandidateId(row["candidate_id"]),
        resume_id=ResumeId(row["resume_id"]),
        parent_version_id=row.get("parent_version_id"),
        version_number=int(row["version_number"]),
        tailored_text=row["tailored_text"],
        operations=tuple(
            operation_from_dict(operation) for operation in row.get("operations") or ()
        ),
        prompt_version=str(row.get("prompt_version") or ""),
        validation_report=dict(row.get("validation_report") or {}),
        tailoring_rationale=row.get("tailoring_rationale"),
        is_ats_safe=bool(row.get("is_ats_safe", True)),
        pdf_object_id=row.get("pdf_object_id"),
    )


__all__ = ["VERSIONS_TABLE", "InMemoryResumeRepository"]
