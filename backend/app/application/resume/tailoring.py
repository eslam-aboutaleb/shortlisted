"""Use case: tailor a resume for a job description (§2.4.4, §2.4.8).

The model returns an operation list over the resume's
own blocks. The use case validates that list against
the real blocks and the resume's own numeric claims
before anything is written, records the attempt, and
commits only when validation passed. A tailoring that
changed a number is blocked, and a blocked tailoring
is never committed.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from app.domain.common.errors import PermanentError
from app.domain.ports import UnitOfWork
from app.domain.resume import (
    ClaimReport,
    ResumeVersionRecord,
    TailoringOperation,
    TailoringRequest,
    apply_operations,
    extract_blocks,
    validate_operations,
)
from app.domain.resume.validation import validate_claims


@dataclass(frozen=True, slots=True)
class TailoringResult:
    """The tailored text, the claims report, and the recorded version."""

    tailored_text: str
    report: ClaimReport
    version: ResumeVersionRecord


async def tailor_resume(
    *,
    uow: UnitOfWork,
    request: TailoringRequest,
    operations: tuple[TailoringOperation, ...],
    prompt_version: str,
    rationale: str | None = None,
) -> TailoringResult:
    """Tailor a stored resume using only operations over its own blocks.

    The operation list is validated against the resume's
    real block ids and the source block's own words and
    numbers; the assembled text is then re-checked at
    claim level. Both gates must pass before a version
    row is written: a failed validation is a
    `PermanentError` and is never committed.
    """
    document = await uow.repositories.resumes.get(
        request.resume_id, candidate_id=request.candidate_id
    )
    if document is None:
        raise PermanentError(
            f"no resume {request.resume_id!r} for this candidate",
            details={"resume_id": str(request.resume_id)},
        )
    if document.is_scanned:
        raise PermanentError(
            "a scanned CV has no reliable text layer, so it cannot be tailored",
            details={"resume_id": str(request.resume_id)},
        )
    if not document.text.strip():
        raise PermanentError(
            "this CV has no text, so it cannot be tailored",
            details={"resume_id": str(request.resume_id)},
        )

    blocks = extract_blocks(document.text)
    validate_operations(operations, {block.id: block for block in blocks})

    tailored_blocks = apply_operations(blocks, operations)
    tailored_text = "\n\n".join(block.rendered for block in tailored_blocks)
    report = validate_claims(document.text, tailored_text)
    if not report.valid:
        raise PermanentError(
            "the tailored text contains numeric claims the source does not back",
            details={
                "resume_id": str(request.resume_id),
                "violations": [violation.claim for violation in report.violations],
            },
        )

    existing = await uow.repositories.resumes.list_versions(
        resume_id=request.resume_id, candidate_id=request.candidate_id
    )
    version = ResumeVersionRecord(
        id=str(uuid.uuid4()),
        candidate_id=request.candidate_id,
        resume_id=request.resume_id,
        parent_version_id=existing[-1].id if existing else None,
        version_number=len(existing) + 1,
        tailored_text=tailored_text,
        operations=operations,
        prompt_version=prompt_version,
        validation_report=report.as_dict(),
        tailoring_rationale=rationale,
        created_at=datetime.now(UTC),
    )
    await uow.repositories.resumes.add_version(version)
    await uow.commit()
    return TailoringResult(tailored_text=tailored_text, report=report, version=version)


__all__ = ["TailoringResult", "tailor_resume"]
