"""Use case: replace the file behind a stored resume, in place.

The row keeps its identity - id, label, kind, parent - and only the
file-derived fields are refreshed, so a variant still points at the
resume it was derived from and the selection chain is never broken by a
replacement.

Two kinds of resume are refused. A tailored resume's text is what the
agent produced for one job description, so pointing it at a different
file would make its text and its bytes disagree. A resume with
derivations has children whose text was extracted from the bytes being
replaced, so it is refused until those are deleted: left in place, a
child silently quotes a file the candidate no longer has.

Replacing with the very same bytes stores nothing new, but the file is
still re-parsed: a re-upload re-renders metadata an older parser may
have got wrong rather than trusting it forever.

The commit comes first and the object is freed afterwards. A replacement
whose row rolled back while its old object was already unlinked would
leave a resume pointing at bytes that no longer exist, which is the one
state a candidate cannot recover from by re-uploading.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from app.application.candidate.ingest_cv import _safe_filename, require_a_supported_cv
from app.application.connections.effective import require_service
from app.application.resume.conflict import (
    ResumeDuplicateBytesError,
    ResumeNotFoundError,
    ResumeNotReplaceableError,
)
from app.application.resume.rules import (
    release_object_if_unreferenced,
    require_no_derivations,
)
from app.domain.candidate.career import ResumeDocument
from app.domain.common.ids import CandidateId, ResumeId
from app.domain.connections.capability import ServiceType
from app.domain.ports import DocumentParser, Storage, UnitOfWork
from app.domain.resume import ResumeKind


@dataclass(frozen=True, slots=True)
class ReplaceResumeResult:
    """The replacement as it now stands, plus what the caller should say."""

    document: ResumeDocument
    #: Parser notes plus one entry when the bytes were already stored.
    warnings: tuple[str, ...] = ()
    #: True when the uploaded bytes were already the stored bytes.
    already_stored: bool = False


async def replace_resume(
    *,
    uow: UnitOfWork,
    storage: Storage,
    parser: DocumentParser,
    candidate_id: CandidateId,
    resume_id: ResumeId,
    filename: str,
    content_type: str | None,
    data: bytes,
) -> ReplaceResumeResult:
    """Replace the stored file behind an original or variant resume.

    The replacement is a `dataclasses.replace` of the stored row, not a new
    document: the id, the candidate scope, the label and the parent linkage
    all survive, so the selection screen sees the same resume carrying new
    bytes. The per-candidate content-hash uniqueness is checked here rather
    than left to the database, so replacing with another resume's file is
    refused with an explanation instead of a constraint error on commit.

    `uploaded_at` is refreshed only when the bytes actually changed. It
    records when the file arrived, and a replacement with the very same
    bytes brought no new file, so the original arrival time is kept.
    """
    document: ResumeDocument | None = await uow.repositories.resumes.get(
        resume_id, candidate_id=candidate_id
    )
    if document is None:
        raise ResumeNotFoundError.for_resume(resume_id)
    if document.kind is ResumeKind.TAILORED:
        raise ResumeNotReplaceableError(
            "a tailored resume is generated from the original, not uploaded; "
            "replace the original instead",
            details={"resume_id": str(resume_id), "kind": document.kind.value},
        )
    await require_no_derivations(
        uow,
        resume_id=resume_id,
        candidate_id=candidate_id,
        message="delete the versions made from this resume first, then replace the file",
    )
    require_a_supported_cv(filename, content_type, parser)

    content_hash = hashlib.sha256(data).hexdigest()
    warnings: list[str] = []
    already_stored = content_hash == document.content_hash
    if already_stored:
        warnings.append("the file is the same as the one already stored")
    else:
        existing = await uow.repositories.resumes.get_by_hash(
            content_hash, candidate_id=candidate_id
        )
        if existing is not None and existing.id != resume_id:
            raise ResumeDuplicateBytesError(
                "another resume already has these bytes",
                details={
                    "resume_id": str(resume_id),
                    "existing_resume_id": str(existing.id),
                },
            )

    await require_service(uow, str(candidate_id), ServiceType.CV_PARSER)
    parsed = await parser.parse(data, filename=filename)
    warnings.extend(str(w) for w in (parsed.metadata or {}).get("warnings", ()))
    if parsed.is_scanned:
        warnings.append("no text layer detected; OCR is not applied")

    if already_stored:
        # No bytes are written, but the row's parse can still be stale, so
        # the derived fields are refreshed from this one.
        updated = await uow.repositories.resumes.update(
            replace(
                document,
                text=parsed.text,
                is_scanned=parsed.is_scanned,
                page_count=parsed.page_count,
            )
        )
        await uow.commit()
        return ReplaceResumeResult(document=updated, warnings=tuple(warnings), already_stored=True)

    old_object_id = document.storage_object_id
    stored = await storage.put(
        data,
        content_type=content_type or "application/octet-stream",
        owner=candidate_id,
        prefix="resume",
    )
    updated = await uow.repositories.resumes.update(
        replace(
            document,
            filename=_safe_filename(filename),
            content_type=content_type or "application/octet-stream",
            content_hash=content_hash,
            storage_object_id=stored.object_id,
            size_bytes=stored.size_bytes,
            text=parsed.text,
            is_scanned=parsed.is_scanned,
            page_count=parsed.page_count,
            uploaded_at=datetime.now(UTC),
        )
    )
    await uow.commit()
    await release_object_if_unreferenced(
        uow=uow, storage=storage, candidate_id=candidate_id, object_id=old_object_id
    )
    return ReplaceResumeResult(document=updated, warnings=tuple(warnings), already_stored=False)


__all__ = ["ReplaceResumeResult", "replace_resume"]
