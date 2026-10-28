"""Response models for the jobs API (spec §73).

The salary models mirror `SalaryInfo` field for field, because a salary
is a *value object*: an amount is meaningless without its currency and
its cadence, and a float cannot represent either without drift. What
arrives here is therefore always `{amount, currency}` inside a stated
`period`, plus the annual and monthly projections - or an explicit
`null` when the posting disclosed nothing. A missing figure is never
rendered as zero.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class MoneyPayload(BaseModel):
    """An amount in one currency. `amount` is a decimal *string*."""

    amount: str
    currency: str


class MoneyRangePayload(BaseModel):
    """A possibly-open-ended range in one currency and period."""

    min: MoneyPayload | None = None
    max: MoneyPayload | None = None


class NormalizedSalaryPayload(BaseModel):
    """One cadence's projection of a salary."""

    annual: MoneyRangePayload | None = None
    monthly: MoneyRangePayload | None = None


class ConvertedSalaryPayload(BaseModel):
    """The reporting-currency views. Absent when no rate was available."""

    egp: NormalizedSalaryPayload | None = None
    usd: NormalizedSalaryPayload | None = None


class OriginalSalaryPayload(BaseModel):
    """The figures exactly as the posting stated them."""

    min: MoneyPayload | None = None
    max: MoneyPayload | None = None
    currency: str | None = None
    period: str = "UNKNOWN"
    raw_text: str | None = None


class SalaryPayload(BaseModel):
    """The complete salary picture of one posting."""

    original: OriginalSalaryPayload = Field(default_factory=OriginalSalaryPayload)
    normalized: NormalizedSalaryPayload = Field(default_factory=NormalizedSalaryPayload)
    converted: ConvertedSalaryPayload = Field(default_factory=ConvertedSalaryPayload)
    bonus: MoneyPayload | None = None
    equity_raw: str | None = None
    state: str = "SALARY_UNKNOWN"


class FitExplanation(BaseModel):
    """One line of the stored fit analysis, tagged by what it is."""

    kind: Literal["strength", "gap", "reason"]
    text: str


class FitDimension(BaseModel):
    """One dimension of the stored five-dimension rubric (v2).

    `evidence` are the career-fact ids or verbatim posting quotes the
    judgment traces to and `gaps` are the checks that could move it:
    both are stored as the analysis reported them, and neither is
    derived at read time. An analysis that carried no rubric returns
    none of these — an empty list is a different statement from a
    dimension nobody scored.
    """

    dimension: str
    score: int
    evidence_tier: str
    evidence: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)


class JobSummary(BaseModel):
    """One job in a list: what a job row renders, not the whole posting."""

    id: str
    title: str
    company: str
    source: str
    url: str
    status: str
    remote_type: str
    employment_type: str
    seniority: str
    location: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    posted_at: datetime | None = None
    discovered_at: datetime
    deadline: datetime | None = None
    apply_url: str | None = None
    easy_apply: bool | None = None
    salary: SalaryPayload | None = None
    #: Null when no analysis is stored. Never a fabricated zero.
    fit_score: int | None = None
    fit_weighted_score: float | None = None
    #: The five-dimension rubric as it was stored. Empty when the
    #: analysis carried none — never invented at read time.
    fit_dimension_scores: list[FitDimension] = Field(default_factory=list)
    strengths: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)

    #: The candidate's own "not interested" decision, when they made one.
    #: A decision about the candidate, never a posting state: `status`
    #: above is the employer's, and dismissing a posting does not move it.
    not_interested: NotInterestedPayload | None = None
    remote_eligibility: dict[str, Any] | None = None
    salary_comparison: dict[str, Any] | None = None


class JobDetail(JobSummary):
    """One job in full: its text, its requirements, and why it scored as it did."""

    description_text: str = ""
    requirements: list[str] = Field(default_factory=list)
    preferred_requirements: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    fit_model_version: str | None = None
    fit_prompt_version: str | None = None
    explanations: list[FitExplanation] = Field(default_factory=list)
    listing_evidence: dict[str, Any] | None = None
    search_review: dict[str, Any] | None = None


class RefreshListingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    eligibility_country: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")


class JobListResponse(BaseModel):
    """One page of the candidate's jobs, in the cursor's order."""

    count_available: bool = False
    total_matching: int | None = None
    items: list[JobSummary] = Field(default_factory=list)
    next_cursor: str | None = None
    has_more: bool = False


class ShortlistResponse(BaseModel):
    """The job's status after a shortlist change."""

    job_id: str
    status: str
    shortlisted: bool


class NotInterestedPayload(BaseModel):
    """The candidate's own "not interested" decision about one posting."""

    #: The candidate's own words, or null when they gave none.
    reason: str | None = None
    #: When the decision was recorded, as the store holds it.
    decided_at: datetime | None = None


class NotInterestedRequest(BaseModel):
    """A dismissal, with the optional short reason the candidate typed."""

    reason: str | None = Field(default=None, max_length=500)


class NotInterestedResponse(BaseModel):
    """The stored decision after a write, or its removal."""

    job_id: str
    not_interested: bool
    reason: str | None = None
    decided_at: datetime | None = None


__all__ = [
    "ConvertedSalaryPayload",
    "FitDimension",
    "FitExplanation",
    "JobDetail",
    "JobListResponse",
    "JobSummary",
    "MoneyPayload",
    "MoneyRangePayload",
    "NormalizedSalaryPayload",
    "NotInterestedPayload",
    "NotInterestedRequest",
    "NotInterestedResponse",
    "OriginalSalaryPayload",
    "SalaryPayload",
    "ShortlistResponse",
]
