"""Pydantic schemas for the settings API.

Field names mirror `SearchPreferences.to_dict()` exactly, so a
request payload converts with `SearchPreferences.from_dict` and
a result serializes with `to_dict`: the API surface and the
persisted configuration cannot drift apart. Field types are the
domain's own enums, so an invalid value is a 422 naming the
field before it reaches the domain.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.domain.common.text_norm import Seniority
from app.domain.job.job import RemoteType
from app.domain.job.remote_eligibility import EligibilityPolicy
from app.domain.job_search.preferences import (
    DEFAULT_DISCOVER,
    DEFAULT_MAX_AGE_DAYS,
    DEFAULT_OVERFETCH_FACTOR,
    DEFAULT_PREPARE,
    DEFAULT_SHORTLIST,
    DEFAULT_SUBMIT,
    CompanyMatchMode,
    Complexity,
    EmploymentType,
    RemoteScope,
)


class CompanyFilterSchema(BaseModel):
    """An allow/deny list of companies plus how names are matched."""

    names: list[str] = Field(default_factory=list)
    mode: CompanyMatchMode = CompanyMatchMode.SUBSTRING


class SearchLimitsSchema(BaseModel):
    """Per-cycle budgets."""

    discover: int = DEFAULT_DISCOVER
    shortlist: int = DEFAULT_SHORTLIST
    prepare: int = DEFAULT_PREPARE
    submit: int = DEFAULT_SUBMIT
    #: How far a cycle may widen a zero-auth source's fetch above
    #: `discover` (1.0 is no widening). Credential-needing and metered
    #: sources always use the plain cap.
    overfetch_factor: float = DEFAULT_OVERFETCH_FACTOR


class SearchPreferencesSchema(BaseModel):
    """Every persisted search preference (spec §56)."""

    included_roles: list[str] = Field(default_factory=list)
    excluded_roles: list[str] = Field(default_factory=list)
    role_aliases: dict[str, str] = Field(default_factory=dict)
    locations: list[str] = Field(default_factory=list)
    remote_scope: RemoteScope = RemoteScope.UNKNOWN
    employment_types: list[EmploymentType] = Field(default_factory=list)
    seniority_levels: list[Seniority] = Field(default_factory=list)
    #: The work arrangements the candidate accepts. Empty accepts every
    #: arrangement, which is the behaviour a candidate who never saw the
    #: option expects. The vocabulary is the posting's own.
    workplace_types: list[RemoteType] = Field(default_factory=list)
    include_worldwide_remote: bool = True
    eligibility_country: str | None = None
    eligibility_policy: EligibilityPolicy = EligibilityPolicy.ALLOW_UNKNOWN_FOR_REVIEW
    min_experience_years: int = 0
    #: Keys are `CURRENCY/PERIOD`, e.g. `EGP/MONTH`.
    salary_floors: dict[str, int] = Field(default_factory=dict)
    require_disclosed_salary: bool = False
    excluded_companies: CompanyFilterSchema = Field(default_factory=CompanyFilterSchema)
    preferred_companies: CompanyFilterSchema = Field(default_factory=CompanyFilterSchema)
    max_age_days: int = DEFAULT_MAX_AGE_DAYS
    complexity_ceiling: Complexity = Complexity.UNKNOWN
    technologies: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
    industries: list[str] = Field(default_factory=list)
    limits: SearchLimitsSchema = Field(default_factory=SearchLimitsSchema)


class SettingsPayload(SearchPreferencesSchema):
    """The full preferences plus the version they were read at.

    `version` is the expected version: the write is rejected with
    a 409 when the stored preferences have moved on since.
    """

    version: int = Field(ge=0, description="The version this update is based on")


class SettingsResponse(SearchPreferencesSchema):
    """The stored preferences plus the version they are now at."""

    version: int


__all__ = [
    "CompanyFilterSchema",
    "SearchLimitsSchema",
    "SearchPreferencesSchema",
    "SettingsPayload",
    "SettingsResponse",
]
