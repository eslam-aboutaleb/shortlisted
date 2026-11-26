"""Response and request models for the candidate profile API.

The response models are what the onboarding wizard renders, so their
field names are the wire contract and a rename is a breaking change.
The request models are narrower than the domain objects on purpose: a
profile write carries the fields the candidate may correct and nothing
else, because `original_resume_id`, `extracted_at`, `evidence`, `origin`
and `confidence` are not the candidate's to set.

Extra keys are ignored rather than refused. The wizard PUTs back the
whole profile it read, including the two response-only fields, so a
strict model would reject the client's own echo of this contract.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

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
    """One career fact with provenance and application-use permission."""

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


class ProfileEditPayload(BaseModel):
    """The candidate's own corrections to the extracted profile.

    `full_name` and `email` are required: the domain object has no
    form without them, so a payload that dropped either would be
    asking for a profile with no identity. Every other field may be
    empty, and an empty string means "the candidate does not have
    one of these" rather than "leave it alone" - this is a PUT, not
    a PATCH, so what arrives replaces what is stored.
    """

    full_name: str = Field(min_length=1)
    email: str = Field(min_length=1)
    phone: str | None = None
    location_city: str | None = None
    location_country: str | None = None
    headline: str | None = None
    summary: str | None = None
    links: list[str] = Field(default_factory=list)


class FactEditPayload(BaseModel):
    """The candidate's corrections to one career fact.

    A PATCH: only the fields the request carries are applied, so
    clearing a field is done by carrying it as an empty string and
    leaving one alone is done by omitting it. `category`, `evidence`,
    `origin` and `confidence` are not in this model, so a write
    through here cannot move a fact between categories or re-point
    the evidence it is grounded in.
    """

    title: str | None = None
    organization: str | None = None
    description: str | None = None
    started_on: date | None = None
    ended_on: date | None = None
    months_duration: int | None = Field(default=None, ge=0)
    allowed_for_application: bool | None = None
    is_current: bool | None = None


__all__ = [
    "CandidateProfileResponse",
    "CareerFactResponse",
    "EvidenceSpanResponse",
    "FactEditPayload",
    "ProfileEditPayload",
]


class ManualFactPayload(BaseModel):
    """Authored statement only. Evidence identity, provenance and permission are server-owned."""

    model_config = ConfigDict(extra="forbid")
    category: FactCategory
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
    statement: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20000)
    ]
    organization: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
        | None
    ) = None
