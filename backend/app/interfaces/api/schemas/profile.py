"""Response models for the candidate profile API."""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, Field

from app.domain.candidate.career import EvidenceKind, FactCategory, FactOrigin


class EvidenceSpanResponse(BaseModel):
    """Where a claim came from: a character span in a source document."""

    source_id: str
    source_kind: EvidenceKind
    start: int
    end: int
    excerpt: str
    section: str | None = None


class CareerFactResponse(BaseModel):
    """One verified career fact, with its provenance."""

    id: str
    category: FactCategory
    title: str
    organization: str | None = None
    description: str | None = None
    started_on: date | None = None
    ended_on: date | None = None
    months_duration: int | None = None
    origin: FactOrigin
    confidence: float
    allowed_for_application: bool = True
    is_current: bool = False
    evidence: list[EvidenceSpanResponse] = Field(default_factory=list)


class CandidateProfileResponse(BaseModel):
    """The structured profile extracted from the CV.

    Deliberately has no demographic fields (spec §20): there is
    nowhere for one to appear in a response.
    """

    full_name: str
    email: str
    phone: str | None = None
    location_city: str | None = None
    location_country: str | None = None
    headline: str | None = None
    summary: str | None = None
    links: list[str] = Field(default_factory=list)
    original_resume_id: str | None = None
    extracted_at: datetime | None = None


__all__ = [
    "CandidateProfileResponse",
    "CareerFactResponse",
    "EvidenceSpanResponse",
]
