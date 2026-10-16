"""Use case: render a tailored version to a PDF artifact (§2.4.5, §2.4.6).

The use case loads the resume and its latest
tailored version, renders the version's content
blocks, validates the rendered artifact against
the ATS format rules, stores it encrypted, and
records the stored object on the version row.

Two gates, in order:

* **A version must exist.** Rendering without a
  tailored version is a programming error at best
  and a silent empty PDF at worst, so it is
  refused with an explanation that tailoring must
  run first.
* **The artifact must be ATS-safe.** A PDF an ATS
  cannot parse is worse than no PDF - it is a
  silent rejection at the employer - so a failed
  validation refuses the render before anything is
  stored, and the version row keeps its
  pre-render state.

The renderer and the validator are ports defined
here and implemented in
`app.infrastructure.resume`: the application layer
never imports Playwright, pdfminer or Jinja2.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, ResumeId
from app.domain.ports import Storage, StoredObject, UnitOfWork
from app.domain.resume import ContentBlock, ResumeVersionRecord, apply_operations, extract_blocks


@runtime_checkable
class ResumeRenderer(Protocol):
    """Renders resume content blocks to portable artifacts."""

    async def render_pdf(self, blocks: tuple[ContentBlock, ...], *, title: str) -> bytes: ...

    async def render_docx(self, blocks: tuple[ContentBlock, ...], *, title: str) -> bytes: ...


@runtime_checkable
class AtsArtifactValidator(Protocol):
    """Validates a rendered artifact against the ATS format rules.

    Returns the report as a JSON-safe dict, which is
    exactly the shape the version row's
    `validation_report` column stores.
    """

    async def validate(self, pdf_bytes: bytes, *, filename: str) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class RenderResult:
    """The rendered artifact, where it was stored, and the version."""

    pdf_bytes: bytes
    stored_object: StoredObject
    version: ResumeVersionRecord
    ats_report: dict[str, Any]


async def render_resume_pdf(
    *,
    uow: UnitOfWork,
    storage: Storage,
    renderer: ResumeRenderer,
    ats_validator: AtsArtifactValidator,
    candidate_id: CandidateId,
    resume_id: ResumeId,
    version_id: str | None = None,
    title_override: str | None = None,
) -> RenderResult:
    """Render a tailored version of a resume to PDF.

    The render is grounded in the version's own
    tailored text - never in the original upload - so
    what the candidate tailored is what gets sent.
    The artifact is validated before it is stored: a
    render that fails ATS validation stores nothing
    and leaves the version row untouched.
    """
    document = await uow.repositories.resumes.get(resume_id, candidate_id=candidate_id)
    if document is None:
        raise PermanentError(
            f"no resume {resume_id!r} for this candidate",
            details={"resume_id": str(resume_id)},
        )
    versions = await uow.repositories.resumes.list_versions(
        resume_id=resume_id, candidate_id=candidate_id
    )
    if not versions:
        raise PermanentError(
            "this resume has no tailored version yet; run tailoring before rendering a PDF",
            details={"resume_id": str(resume_id)},
        )
    version = (
        next((item for item in versions if item.id == version_id), None)
        if version_id is not None
        else versions[-1]
    )
    if version is None:
        raise PermanentError(
            "this tailored version does not belong to the selected resume",
            details={"resume_id": str(resume_id), "version_id": version_id},
        )
    if not version.tailored_text.strip():
        raise PermanentError(
            "this version has no tailored text; run tailoring before rendering a PDF",
            details={"resume_id": str(resume_id), "version_id": version.id},
        )

    blocks = extract_blocks(version.tailored_text)
    if version.operations:
        # The text column is the durable output, while the operation list also
        # carries presentation metadata such as project emphasis. Reconstruct
        # the operations against the immutable source and use them only when
        # their text exactly matches the recorded output.
        reconstructed = apply_operations(extract_blocks(document.text), version.operations)
        reconstructed_text = "\n\n".join(block.rendered for block in reconstructed)
        if reconstructed_text == version.tailored_text:
            blocks = reconstructed
    title = title_override or document.label or document.filename or "Resume"
    pdf_bytes = await renderer.render_pdf(blocks, title=title)

    # The label may already carry an extension; never double it.
    filename = title if title.lower().endswith(".pdf") else f"{title}.pdf"
    ats_report = await ats_validator.validate(pdf_bytes, filename=filename)
    if not ats_report.get("valid"):
        raise PermanentError(
            "the rendered PDF failed ATS format validation",
            details={
                "resume_id": str(resume_id),
                "version_id": version.id,
                "violations": list(ats_report.get("violations") or ()),
            },
        )

    stored = await storage.put(
        pdf_bytes,
        content_type="application/pdf",
        owner=candidate_id,
        prefix="resume-pdf",
    )
    # The claim report from tailoring stays the root of the
    # version's validation record; the ATS verdict joins it
    # under its own key, so both gates are auditable.
    validation_report: dict[str, Any] = {
        **version.validation_report,
        "ats": ats_report,
    }
    version = await uow.repositories.resumes.record_pdf_object(
        version.id,
        candidate_id=candidate_id,
        pdf_object_id=stored.object_id,
        is_ats_safe=True,
        validation_report=validation_report,
    )
    if version is None:
        raise PermanentError(
            "the tailored version changed while it was being rendered",
            details={"resume_id": str(resume_id), "version_id": version_id or versions[-1].id},
        )
    await uow.commit()
    return RenderResult(
        pdf_bytes=pdf_bytes,
        stored_object=stored,
        version=version,
        ats_report=ats_report,
    )


__all__ = [
    "AtsArtifactValidator",
    "RenderResult",
    "ResumeRenderer",
    "render_resume_pdf",
]
