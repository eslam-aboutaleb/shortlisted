"""Use case: create a labelled resume variant (master plan §2.4.2).

A variant is a labelled, one-level derivation of the
original upload. Only an original may be derived from,
and the chain is exactly one level deep: the variant
points at the upload it re-formats, and deriving from
a variant is refused by the domain entity itself.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from app.domain.candidate.career import ResumeDocument
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, ResumeId
from app.domain.common.text_norm import stable_hash
from app.domain.ports import UnitOfWork
from app.domain.resume import Resume, ResumeKind, to_selection_resume


@dataclass(frozen=True, slots=True)
class VariantResult:
    """The derived variant, as the selection screen sees it."""

    resume: Resume


async def create_resume_variant(
    *,
    uow: UnitOfWork,
    candidate_id: CandidateId,
    original_resume_id: ResumeId,
    label: str,
) -> VariantResult:
    """Derive a labelled variant from the candidate's original upload.

    The variant shares the original's stored object until it is
    rendered into a file of its own, so its content hash is
    derived from the original's hash and the label: distinct
    from the original's, which is what the per-candidate
    content-hash uniqueness relies on, and deterministic, so
    deriving the same variant twice yields the same identity.
    """
    if not label.strip():
        raise PermanentError(
            "a variant needs a label",
            details={"candidate_id": str(candidate_id)},
        )
    document = await uow.repositories.resumes.get(original_resume_id, candidate_id=candidate_id)
    if document is None:
        raise PermanentError(
            f"no resume {original_resume_id!r} for this candidate",
            details={"resume_id": str(original_resume_id)},
        )
    if document.kind is not ResumeKind.ORIGINAL:
        raise PermanentError(
            "only an original resume can be derived from",
            details={
                "resume_id": str(original_resume_id),
                "kind": document.kind.value,
            },
        )

    original = to_selection_resume(document)
    variant = original.derive(
        id=ResumeId(str(uuid.uuid4())),
        label=label,
        file_ref=document.storage_object_id,
        content_hash=stable_hash(document.content_hash, label),
        created_at=datetime.now(UTC),
    )
    await uow.repositories.resumes.add(_variant_document(document, variant))
    await uow.commit()
    return VariantResult(resume=variant)


def _variant_document(original: ResumeDocument, variant: Resume) -> ResumeDocument:
    """The variant as a persisted document.

    The text is the original's until a render replaces it;
    the identity - label, kind, parent - is the variant's.
    """
    return ResumeDocument(
        id=variant.id,
        candidate_id=original.candidate_id,
        filename=original.filename,
        content_type=original.content_type,
        content_hash=variant.content_hash,
        storage_object_id=variant.file_ref,
        size_bytes=original.size_bytes,
        text=original.text,
        label=variant.label,
        kind=variant.kind,
        parent_resume_id=variant.parent_resume_id,
        is_scanned=original.is_scanned,
        page_count=original.page_count,
        uploaded_at=variant.created_at,
    )


__all__ = ["VariantResult", "create_resume_variant"]
