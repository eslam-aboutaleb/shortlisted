"""Job-specific resume rating and evidence-safe tailoring endpoints."""

from __future__ import annotations

from typing import Any, cast

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.application.resume.rating import rate_resume_for_job
from app.application.resume.render import AtsArtifactValidator, ResumeRenderer
from app.application.resume.tailor_for_job import tailor_resume_for_job
from app.domain.common.ids import JobId, ResumeId
from app.domain.ports import LLMProvider, Storage, UnitOfWork
from app.interfaces.api.routers.deps import Depends_principal
from app.interfaces.api.routers.resumes import (
    Depends_ats_validator,
    Depends_renderer,
    Depends_storage,
    Depends_uow,
)

router = APIRouter(prefix="/resumes", tags=["resume coaching"])


class RequirementRatingResponse(BaseModel):
    id: str
    kind: str
    text: str
    status: str
    evidence_quote: str
    explanation: str
    recommendation: str


class ResumeJobRatingResponse(BaseModel):
    resume_id: str
    job_id: str
    job_title: str
    company: str
    score: int | None
    required_coverage: int | None
    preferred_coverage: int | None
    summary: str
    requirements: list[RequirementRatingResponse]


class TailorResumeRequest(BaseModel):
    instructions: str = Field(default="", max_length=2000)


class TailoredResumeResponse(BaseModel):
    resume_id: str
    label: str
    filename: str
    kind: str
    parent_resume_id: str
    job_id: str
    version_id: str
    tailored_text: str
    rationale: str
    claim_report: dict[str, Any]
    ats_report: dict[str, Any]


def _llm_or_service_unavailable(request: Request) -> LLMProvider:
    llm = getattr(request.app.state, "llm", None)
    if llm is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="AI assistance is not configured.",
        )
    return cast(LLMProvider, llm)


@router.post(
    "/{resume_id}/jobs/{job_id}/rating",
    response_model=ResumeJobRatingResponse,
    summary="Rate a resume against a job's stated requirements",
)
async def rate_resume_for_job_endpoint(
    *,
    resume_id: str,
    job_id: str,
    request: Request,
    principal: Any = Depends_principal,
    uow: UnitOfWork = Depends_uow,
) -> ResumeJobRatingResponse:
    """Return criterion-level evidence and a computed coverage estimate."""
    llm = _llm_or_service_unavailable(request)
    async with uow:
        rating = await rate_resume_for_job(
            uow=uow,
            llm=llm,
            candidate_id=principal.candidate_id,
            resume_id=ResumeId(resume_id),
            job_id=JobId(job_id),
        )
    return ResumeJobRatingResponse(
        resume_id=rating.resume_id,
        job_id=rating.job_id,
        job_title=rating.job_title,
        company=rating.company,
        score=rating.score,
        required_coverage=rating.required_coverage,
        preferred_coverage=rating.preferred_coverage,
        summary=rating.summary,
        requirements=[
            RequirementRatingResponse(
                id=item.id,
                kind=item.kind,
                text=item.text,
                status=item.status,
                evidence_quote=item.evidence_quote,
                explanation=item.explanation,
                recommendation=item.recommendation,
            )
            for item in rating.requirements
        ],
    )


@router.post(
    "/{resume_id}/jobs/{job_id}/tailoring",
    response_model=TailoredResumeResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a grounded, job-specific resume",
)
async def tailor_resume_for_job_endpoint(
    *,
    resume_id: str,
    job_id: str,
    body: TailorResumeRequest,
    request: Request,
    principal: Any = Depends_principal,
    uow: UnitOfWork = Depends_uow,
    storage: Storage = Depends_storage,
    renderer: ResumeRenderer = Depends_renderer,
    ats_validator: AtsArtifactValidator = Depends_ats_validator,
) -> TailoredResumeResponse:
    """Create an ATS-checked PDF and save it as a selectable tailored resume."""
    llm = _llm_or_service_unavailable(request)
    async with uow:
        result = await tailor_resume_for_job(
            uow=uow,
            llm=llm,
            storage=storage,
            renderer=renderer,
            ats_validator=ats_validator,
            candidate_id=principal.candidate_id,
            resume_id=ResumeId(resume_id),
            job_id=JobId(job_id),
            instructions=body.instructions.strip(),
        )
    return TailoredResumeResponse(
        resume_id=str(result.resume.id),
        label=result.resume.label,
        filename=result.resume.filename,
        kind=result.resume.kind.value,
        parent_resume_id=str(result.resume.parent_resume_id or ""),
        job_id=job_id,
        version_id=result.version_id,
        tailored_text=result.tailored_text,
        rationale=result.rationale,
        claim_report=result.claim_report,
        ats_report=result.ats_report,
    )


__all__ = ["router"]
