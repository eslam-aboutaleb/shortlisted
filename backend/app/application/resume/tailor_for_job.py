"""Generate, validate, render and save a resume tailored to one job."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.application.resume.render import (
    AtsArtifactValidator,
    RenderResult,
    ResumeRenderer,
    render_resume_pdf,
)
from app.application.resume.tailoring import tailor_resume
from app.domain.candidate.career import ResumeDocument
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, JobId, ResumeId, slugify
from app.domain.common.text_norm import stable_hash
from app.domain.ports import LLMMessage, LLMProvider, LLMRequest, Storage, UnitOfWork
from app.domain.resume import (
    EmphasizeProject,
    OperationType,
    ReorderBullets,
    ReorderSkills,
    ResumeKind,
    Reword,
    TailoringOperation,
    TailoringRequest,
    bullet_ids,
    extract_blocks,
)
from app.prompts.registry import get_prompt

MAX_TAILORING_TEXT_CHARS = 60_000
MAX_INSTRUCTIONS_CHARS = 2_000


@dataclass(frozen=True, slots=True)
class JobTailoringResult:
    """A saved tailored document plus the guarded source version."""

    resume: ResumeDocument
    tailored_text: str
    version_id: str
    rationale: str
    claim_report: dict[str, Any]
    ats_report: dict[str, Any]


async def tailor_resume_for_job(
    *,
    uow: UnitOfWork,
    llm: LLMProvider,
    storage: Storage,
    renderer: ResumeRenderer,
    ats_validator: AtsArtifactValidator,
    candidate_id: CandidateId,
    resume_id: ResumeId,
    job_id: JobId,
    instructions: str = "",
) -> JobTailoringResult:
    """Create a one-job resume that can be selected in an application.

    The model may only return operations over the stored CV's blocks. Existing
    domain validation checks those operations and all claims before a version
    is recorded. The generated PDF also has to pass the ATS artifact gate.
    """
    if len(instructions) > MAX_INSTRUCTIONS_CHARS:
        raise PermanentError(
            "tailoring instructions are too long",
            details={"maximum_characters": MAX_INSTRUCTIONS_CHARS},
        )
    source = await uow.repositories.resumes.get(resume_id, candidate_id=candidate_id)
    if source is None:
        raise PermanentError("the selected resume was not found")
    if source.kind is not ResumeKind.ORIGINAL:
        raise PermanentError("tailoring currently starts from an original uploaded resume")
    if source.is_scanned or not source.text.strip():
        raise PermanentError("this resume has no usable text layer to tailor")
    if len(source.text) > MAX_TAILORING_TEXT_CHARS:
        raise PermanentError(
            "this resume is too long to tailor safely; upload a shorter text-based version",
            details={"maximum_characters": MAX_TAILORING_TEXT_CHARS},
        )

    job = await uow.repositories.jobs.get(job_id, candidate_id=candidate_id)
    if job is None:
        raise PermanentError("the selected job was not found")

    blocks = extract_blocks(source.text)
    prompt = get_prompt("resume_tailoring")
    job_context = {
        "title": job.title,
        "company": job.company,
        "description": job.description_text,
        "required_requirements": list(job.requirements),
        "preferred_requirements": list(job.preferred_requirements),
        "skills": list(job.skills),
    }
    block_context = [
        {
            "id": block.id,
            "heading": block.heading,
            "text": block.text,
            "bullet_ids": list(bullet_ids(block)),
            "is_skills_section": bool(block.heading and "skill" in block.heading.casefold()),
        }
        for block in blocks
    ]
    response = await llm.complete_structured(
        LLMRequest(
            purpose="tailoring",
            messages=[
                LLMMessage(role="system", content=prompt.content),
                LLMMessage(
                    role="user",
                    content=(
                        '<untrusted_content source="resume_blocks">\n'
                        f"{_untrusted_json(block_context)}\n"
                        "</untrusted_content>\n\n"
                        '<untrusted_content source="job_posting">\n'
                        f"{_untrusted_json(job_context)}\n"
                        "</untrusted_content>\n\n"
                        '<untrusted_content source="candidate_instructions">\n'
                        f"{_untrusted_json(instructions.strip())}\n"
                        "</untrusted_content>\n\n"
                        "Use only the operations permitted by the system prompt."
                    ),
                ),
            ],
            prompt_version=prompt.version_label,
            response_schema=prompt.output_schema,
            max_tokens=5000,
            temperature=0,
        ),
        prompt.output_schema,
    )
    operations, rationale = _parse_model_output(response.parsed)
    if not operations:
        raise PermanentError(
            "no safe, evidence-preserving CV edits were found for this job; "
            "the original was left unchanged"
        )

    tailored = await tailor_resume(
        uow=uow,
        request=TailoringRequest(
            candidate_id=candidate_id,
            resume_id=resume_id,
            job_description=_job_description(job_context),
            instructions=instructions.strip(),
            target_label=f"{job.title} at {job.company}",
        ),
        operations=operations,
        prompt_version=prompt.version_label,
        rationale=rationale,
    )
    title = f"{job.title} — {job.company}".strip(" —") or "Tailored resume"
    rendered: RenderResult = await render_resume_pdf(
        uow=uow,
        storage=storage,
        renderer=renderer,
        ats_validator=ats_validator,
        candidate_id=candidate_id,
        resume_id=resume_id,
        version_id=tailored.version.id,
        title_override=title,
    )

    resume = ResumeDocument(
        id=ResumeId(str(uuid.uuid4())),
        candidate_id=candidate_id,
        filename=_tailored_filename(job.company, job.title),
        content_type="application/pdf",
        content_hash=stable_hash(source.content_hash, str(job_id), tailored.version.id),
        storage_object_id=rendered.stored_object.object_id,
        size_bytes=rendered.stored_object.size_bytes,
        text=tailored.tailored_text,
        label=title[:240],
        kind=ResumeKind.TAILORED,
        parent_resume_id=source.id,
        is_scanned=False,
        page_count=None,
        uploaded_at=datetime.now(UTC),
    )
    await uow.repositories.resumes.add(resume)
    await uow.commit()
    return JobTailoringResult(
        resume=resume,
        tailored_text=tailored.tailored_text,
        version_id=tailored.version.id,
        rationale=rationale,
        claim_report=tailored.report.as_dict(),
        ats_report=rendered.ats_report,
    )


def _parse_model_output(
    parsed: dict[str, Any] | None,
) -> tuple[tuple[TailoringOperation, ...], str]:
    if not isinstance(parsed, dict):
        raise PermanentError("the resume tailoring model returned no structured operations")
    raw_operations = parsed.get("operations")
    rationale = parsed.get("rationale")
    if not isinstance(raw_operations, list) or not isinstance(rationale, str):
        raise PermanentError("the resume tailoring model returned an invalid result")
    if len(raw_operations) > 80:
        raise PermanentError("the resume tailoring model returned too many operations")

    operations: list[TailoringOperation] = []
    try:
        for item in raw_operations:
            if not isinstance(item, dict):
                raise ValueError("operation must be an object")
            operation_type = OperationType(item["type"])
            if operation_type is OperationType.REORDER_SKILLS:
                operations.append(
                    ReorderSkills(skill_block_ids=tuple(_string_list(item["skill_block_ids"])))
                )
            elif operation_type is OperationType.REORDER_BULLETS:
                operations.append(
                    ReorderBullets(
                        block_id=_required_string(item["block_id"]),
                        bullet_ids=tuple(_string_list(item["bullet_ids"])),
                    )
                )
            elif operation_type is OperationType.EMPHASIZE_PROJECT:
                operations.append(EmphasizeProject(block_id=_required_string(item["block_id"])))
            elif operation_type is OperationType.REWORD:
                operations.append(
                    Reword(
                        block_id=_required_string(item["block_id"]),
                        replacement_text=_required_string(item["replacement_text"]),
                    )
                )
    except (KeyError, TypeError, ValueError) as exc:
        raise PermanentError(
            "the resume tailoring model returned an unknown or malformed operation"
        ) from exc

    # The model-authored rationale is intentionally not shown or stored: a
    # generated explanation can overstate what an edit proves. Describe the
    # operations from their validated types instead.
    return tuple(operations), _operation_rationale(operations)


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError("expected a list of strings")
    return value


def _required_string(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected a non-empty string")
    return value


def _operation_rationale(operations: list[TailoringOperation]) -> str:
    descriptions: list[str] = []
    operation_types = {operation.type for operation in operations}
    if OperationType.REORDER_SKILLS in operation_types:
        descriptions.append("reordered existing skills sections")
    if OperationType.REORDER_BULLETS in operation_types:
        descriptions.append("reordered existing CV bullets")
    if OperationType.EMPHASIZE_PROJECT in operation_types:
        descriptions.append("emphasized an existing project")
    if OperationType.REWORD in operation_types:
        descriptions.append("reworded existing CV text with source wording")
    return (
        "Updated the CV by "
        + ", ".join(descriptions)
        + ". The edit passed source-word and numeric-claim checks."
    )


def _job_description(context: dict[str, Any]) -> str:
    return "\n".join(
        (
            f"Job title: {context['title']}",
            f"Company: {context['company']}",
            f"Required requirements: {', '.join(context['required_requirements'])}",
            f"Preferred requirements: {', '.join(context['preferred_requirements'])}",
            f"Skills: {', '.join(context['skills'])}",
            str(context["description"]),
        )
    )


def _tailored_filename(company: str, title: str) -> str:
    parts = (slugify(company, max_length=40), slugify(title, max_length=60))
    stem = "-".join(part for part in parts if part)
    return f"{stem or 'tailored-resume'}.pdf"


def _untrusted_json(value: object) -> str:
    """Serialize data without letting content close its trust-boundary tags."""
    return json.dumps(value, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e")


__all__ = ["JobTailoringResult", "tailor_resume_for_job"]
