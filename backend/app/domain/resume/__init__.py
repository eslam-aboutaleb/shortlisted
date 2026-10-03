"""Domain layer: resume. Framework-free.

`Resume` is the selection view of a stored CV;
`ResumeDocument` (in `app.domain.candidate.career`)
is the parsed upload. `to_selection_resume` maps one
onto the other. The mapping lives here rather than in
`career` because the selection strategies consume
`Resume`, and here rather than in `resume.py` because
that module must stay importable without the candidate
package: `career` imports `ResumeKind` from it, so a
module-level import of `career` in this package would
be circular. The annotation is resolved lazily, which
is all the mapping needs - it only reads attributes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.domain.resume.resume import Resume, ResumeKind
from app.domain.resume.selection import (
    BestMatchStrategy,
    GeneralStrategy,
    RoleFamilyStrategy,
)
from app.domain.resume.tailoring import (
    ContentBlock,
    EmphasizeProject,
    OperationType,
    ReorderBullets,
    ReorderSkills,
    ResumeVersionRecord,
    Reword,
    TailoringOperation,
    TailoringRequest,
    apply_operations,
    bullet_ids,
    extract_blocks,
    operation_from_dict,
    operation_to_dict,
    operations_from_dicts,
    operations_to_dicts,
    validate_operations,
)
from app.domain.resume.validation import (
    ClaimReport,
    ClaimViolation,
    numeric_claims,
    validate_claims,
)

if TYPE_CHECKING:
    from app.domain.candidate.career import ResumeDocument


def to_selection_resume(document: ResumeDocument) -> Resume:
    """Map a stored `ResumeDocument` onto the selection `Resume`.

    An upload is the candidate's original resume; until
    the candidate names a derivation, its label is the
    filename it was uploaded from.
    """
    return Resume(
        id=document.id,
        candidate_id=document.candidate_id,
        label=document.label or document.filename,
        kind=document.kind,
        file_ref=document.storage_object_id,
        content_hash=document.content_hash,
        parent_resume_id=document.parent_resume_id,
        created_at=document.uploaded_at,
    )


__all__ = [
    "BestMatchStrategy",
    "ClaimReport",
    "ClaimViolation",
    "ContentBlock",
    "EmphasizeProject",
    "GeneralStrategy",
    "OperationType",
    "ReorderBullets",
    "ReorderSkills",
    "Resume",
    "ResumeKind",
    "ResumeVersionRecord",
    "Reword",
    "RoleFamilyStrategy",
    "TailoringOperation",
    "TailoringRequest",
    "apply_operations",
    "bullet_ids",
    "extract_blocks",
    "numeric_claims",
    "operation_from_dict",
    "operation_to_dict",
    "operations_from_dicts",
    "operations_to_dicts",
    "to_selection_resume",
    "validate_claims",
    "validate_operations",
]
