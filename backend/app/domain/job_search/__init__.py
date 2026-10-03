"""Domain layer: job_search. Framework-free."""

from app.domain.job_search.preferences import (
    DEFAULT_DISCOVER,
    DEFAULT_MAX_AGE_DAYS,
    DEFAULT_PREPARE,
    DEFAULT_SHORTLIST,
    DEFAULT_SUBMIT,
    MAX_DISCOVER,
    MAX_PREPARE,
    MAX_SHORTLIST,
    MAX_SUBMIT,
    CompanyFilter,
    CompanyMatchMode,
    Complexity,
    EmploymentType,
    RemoteScope,
    SearchLimits,
    SearchPreferences,
)

__all__ = [
    "DEFAULT_DISCOVER",
    "DEFAULT_MAX_AGE_DAYS",
    "DEFAULT_PREPARE",
    "DEFAULT_SHORTLIST",
    "DEFAULT_SUBMIT",
    "MAX_DISCOVER",
    "MAX_PREPARE",
    "MAX_SHORTLIST",
    "MAX_SUBMIT",
    "CompanyFilter",
    "CompanyMatchMode",
    "Complexity",
    "EmploymentType",
    "RemoteScope",
    "SearchLimits",
    "SearchPreferences",
]
