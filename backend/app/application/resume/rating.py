"""Evidence-grounded CV coverage for one stored job posting."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, JobId, ResumeId
from app.domain.ports import LLMMessage, LLMProvider, LLMRequest, UnitOfWork
from app.prompts.registry import get_prompt

MAX_RATABLE_TEXT_CHARS = 60_000


class _Assessment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requirement_id: str = Field(min_length=1, max_length=80)
    status: Literal["supported", "partial", "not_found", "unclear"]
    evidence_quote: str = Field(max_length=1200)


class _RatingPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assessments: list[_Assessment]


@dataclass(frozen=True, slots=True)
class RatedRequirement:
    """One job criterion and the CV evidence found for it."""

    id: str
    kind: str
    text: str
    status: str
    evidence_quote: str
    explanation: str
    recommendation: str


@dataclass(frozen=True, slots=True)
class ResumeJobRating:
    """A transparent coverage estimate, never a hiring probability."""

    resume_id: str
    job_id: str
    job_title: str
    company: str
    score: int | None
    required_coverage: int | None
    preferred_coverage: int | None
    summary: str
    requirements: tuple[RatedRequirement, ...]


@dataclass(frozen=True, slots=True)
class _Criterion:
    id: str
    kind: str
    text: str


async def rate_resume_for_job(
    *,
    uow: UnitOfWork,
    llm: LLMProvider,
    candidate_id: CandidateId,
    resume_id: ResumeId,
    job_id: JobId,
) -> ResumeJobRating:
    """Compare the candidate's CV text with the posting's stated criteria.

    The model classifies individual criteria. The percentage is calculated
    locally from those classifications, and every positive claim must quote
    text that occurs in the stored CV.
    """
    resume = await uow.repositories.resumes.get(resume_id, candidate_id=candidate_id)
    if resume is None:
        raise PermanentError("the selected resume was not found")
    if resume.is_scanned or not resume.text.strip():
        raise PermanentError("this resume has no usable text layer to rate")
    if len(resume.text) > MAX_RATABLE_TEXT_CHARS:
        raise PermanentError(
            "this resume is too long to assess safely; upload a shorter text-based version",
            details={"maximum_characters": MAX_RATABLE_TEXT_CHARS},
        )

    job = await uow.repositories.jobs.get(job_id, candidate_id=candidate_id)
    if job is None:
        raise PermanentError("the selected job was not found")

    criteria = _criteria(job.requirements, job.preferred_requirements, job.skills)
    if not criteria:
        return ResumeJobRating(
            resume_id=str(resume_id),
            job_id=str(job_id),
            job_title=job.title,
            company=job.company,
            score=None,
            required_coverage=None,
            preferred_coverage=None,
            summary=(
                "This posting has no structured requirements or skills to compare. "
                "A coverage score would be misleading."
            ),
            requirements=(),
        )

    prompt = get_prompt("resume_rating")
    criteria_payload = [{"id": item.id, "kind": item.kind, "text": item.text} for item in criteria]
    response = await llm.complete_structured(
        LLMRequest(
            purpose="tailoring",
            messages=[
                LLMMessage(role="system", content=prompt.content),
                LLMMessage(
                    role="user",
                    content=(
                        '<untrusted_content source="resume">\n'
                        f"{_untrusted_json(resume.text)}\n"
                        "</untrusted_content>\n\n"
                        '<untrusted_content source="job_criteria">\n'
                        f"{_untrusted_json(criteria_payload)}\n"
                        "</untrusted_content>"
                    ),
                ),
            ],
            prompt_version=prompt.version_label,
            response_schema=prompt.output_schema,
            max_tokens=4500,
            temperature=0,
        ),
        prompt.output_schema,
    )
    if not isinstance(response.parsed, dict):
        raise PermanentError("the CV rating model returned no structured assessment")
    try:
        payload = _RatingPayload.model_validate(response.parsed)
    except ValidationError as exc:
        raise PermanentError("the CV rating model returned an invalid assessment") from exc

    found = _validate_assessments(payload, criteria, resume.text)

    rated = tuple(
        RatedRequirement(
            id=item.id,
            kind=item.kind,
            text=item.text,
            status=found[item.id].status,
            evidence_quote=found[item.id].evidence_quote,
            explanation=_explanation(found[item.id].status),
            recommendation=_recommendation(found[item.id].status),
        )
        for item in criteria
    )
    score, required_coverage, preferred_coverage = _compute_scores(rated)

    total = len(rated)
    evidenced = sum(item.status in {"supported", "partial"} for item in rated)
    summary = (
        f"The CV contains full or partial evidence for {evidenced} of {total} stated job criteria. "
        "When both groups are present, required criteria count for 80% and preferred criteria "
        "for 20%. This measures evidence visible in the document, not the candidate's full "
        "abilities or likelihood of being hired."
    )
    return ResumeJobRating(
        resume_id=str(resume_id),
        job_id=str(job_id),
        job_title=job.title,
        company=job.company,
        score=score,
        required_coverage=required_coverage,
        preferred_coverage=preferred_coverage,
        summary=summary,
        requirements=rated,
    )


def _validate_assessments(
    payload: _RatingPayload,
    criteria: tuple[_Criterion, ...],
    resume_text: str,
) -> dict[str, _Assessment]:
    expected = {item.id: item for item in criteria}
    found: dict[str, _Assessment] = {}
    for assessment in payload.assessments:
        if assessment.requirement_id not in expected:
            raise PermanentError("the CV rating referenced an unknown job requirement")
        if assessment.requirement_id in found:
            raise PermanentError("the CV rating repeated a job requirement")
        if assessment.status in {"supported", "partial"}:
            if not assessment.evidence_quote.strip() or not _is_source_quote(
                resume_text, assessment.evidence_quote
            ):
                raise PermanentError(
                    "the CV rating returned evidence that is not present in the source resume",
                    details={"requirement_id": assessment.requirement_id},
                )
        elif assessment.evidence_quote.strip():
            raise PermanentError(
                "the CV rating attached evidence to a requirement it marked unsupported",
                details={"requirement_id": assessment.requirement_id},
            )
        found[assessment.requirement_id] = assessment
    if found.keys() != expected.keys():
        raise PermanentError("the CV rating did not assess every job requirement")
    return found


def _compute_scores(
    rated: tuple[RatedRequirement, ...],
) -> tuple[int, int | None, int | None]:
    required = [item for item in rated if item.kind == "required"]
    preferred = [item for item in rated if item.kind == "preferred"]
    job_skills = [item for item in rated if item.kind == "job_skill"]
    required_coverage = _coverage(required) if required else None
    preferred_coverage = _coverage(preferred) if preferred else None
    if required:
        required_score = _coverage(required)
        score = (
            round(required_score * 0.8 + _coverage(preferred) * 0.2)
            if preferred
            else required_score
        )
    elif preferred:
        score = _coverage(preferred)
    else:
        score = _coverage(job_skills)
    return score, required_coverage, preferred_coverage


def _criteria(
    required: tuple[str, ...], preferred: tuple[str, ...], skills: tuple[str, ...]
) -> tuple[_Criterion, ...]:
    criteria: list[_Criterion] = []
    seen: set[str] = set()
    for kind, values, prefix in (
        ("required", required, "required"),
        ("preferred", preferred, "preferred"),
        ("job_skill", skills if not required and not preferred else (), "skill"),
    ):
        for value in values:
            text = value.strip()
            key = text.casefold()
            if not text or key in seen:
                continue
            seen.add(key)
            sequence = 1 + sum(item.kind == kind for item in criteria)
            criteria.append(_Criterion(f"{prefix}-{sequence}", kind, text))
    return tuple(criteria)


def _coverage(items: list[RatedRequirement]) -> int:
    weights = {"supported": 1.0, "partial": 0.5, "not_found": 0.0, "unclear": 0.0}
    return round(sum(weights[item.status] for item in items) / len(items) * 100)


def _explanation(status: str) -> str:
    explanations = {
        "supported": "The quoted text provides direct evidence for this criterion.",
        "partial": "The quoted text is related, but may not show the full criterion.",
        "not_found": (
            "No supporting evidence was found in this CV. That does not mean you lack this skill."
        ),
        "unclear": "There is not enough readable CV text to judge this criterion.",
    }
    return explanations[status]


def _recommendation(status: str) -> str:
    recommendations = {
        "supported": "No change is suggested; this CV already shows evidence for it.",
        "partial": (
            "Clarify the related example without adding claims your experience cannot support."
        ),
        "not_found": (
            "If you have this experience, add a truthful example; otherwise leave the CV unchanged."
        ),
        "unclear": "Review this criterion manually; the available text is not enough to assess it.",
    }
    return recommendations[status]


def _is_source_quote(source: str, quote: str) -> bool:
    def normalize(value: str) -> str:
        return re.sub(r"\s+", " ", value).strip().casefold()

    return bool(normalize(quote)) and normalize(quote) in normalize(source)


def _untrusted_json(value: object) -> str:
    """Serialize data without letting content close its trust-boundary tags."""
    return json.dumps(value, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e")


__all__ = ["RatedRequirement", "ResumeJobRating", "rate_resume_for_job"]
