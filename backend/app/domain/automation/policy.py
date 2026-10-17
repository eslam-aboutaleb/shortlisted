"""Automation policy value objects and persistence records.

Spec Plan 42: A versioned, candidate-approved automation policy that governs
scheduled discovery and unattended job applications. Auto-apply is never enabled
by default; recurring submissions require explicit opt-in under the active
policy version.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId


class AutoApplyMode(StrEnum):
    """How autonomous a search or application flow may be (Plan 42)."""

    DISCOVER_ONLY = "DISCOVER_ONLY"
    PREPARE_ONLY = "PREPARE_ONLY"
    REVIEW_EACH = "REVIEW_EACH"
    BATCH_CONFIRMED = "BATCH_CONFIRMED"
    AUTO_APPLY_ELIGIBLE = "AUTO_APPLY_ELIGIBLE"


class SalaryUnknownPolicy(StrEnum):
    """Stance on jobs without salary disclosure."""

    ACCEPT = "ACCEPT"
    REJECT = "REJECT"
    PREFER_STATED = "PREFER_STATED"


@dataclass(frozen=True, slots=True)
class AutomationPolicy:
    """The immutable policy governing discovery and application automation.

    Auto-apply is opt-in only. Changing any field creates a new policy version
    and requires re-confirmation before unattended submissions can occur.
    """

    candidate_id: CandidateId
    mode: AutoApplyMode = AutoApplyMode.REVIEW_EACH
    roles: tuple[str, ...] = ()
    locations: tuple[str, ...] = ()
    seniority_levels: tuple[str, ...] = ()
    remote_types: tuple[str, ...] = ()
    source_allowlist: tuple[str, ...] = ()
    excluded_domains: tuple[str, ...] = ()
    excluded_companies: tuple[str, ...] = ()
    min_fit_score: int = 60
    salary_unknown_policy: SalaryUnknownPolicy = SalaryUnknownPolicy.ACCEPT
    max_apps_per_run: int = 10
    max_apps_per_day: int = 5
    max_apps_per_week: int = 20
    max_apps_per_employer: int = 1
    schedule: str | None = None
    is_recurring_submit: bool = False
    policy_version: int = 1
    confirmed_at: datetime | None = None
    revoked_at: datetime | None = None
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        if not (0 <= self.min_fit_score <= 100):
            raise PermanentError(
                "min_fit_score must be between 0 and 100",
                details={"min_fit_score": self.min_fit_score},
            )
        if self.max_apps_per_run < 1:
            raise PermanentError(
                "max_apps_per_run must be at least 1",
                details={"max_apps_per_run": self.max_apps_per_run},
            )
        if self.max_apps_per_day < 1:
            raise PermanentError(
                "max_apps_per_day must be at least 1",
                details={"max_apps_per_day": self.max_apps_per_day},
            )
        if self.max_apps_per_week < 1:
            raise PermanentError(
                "max_apps_per_week must be at least 1",
                details={"max_apps_per_week": self.max_apps_per_week},
            )
        if self.max_apps_per_employer < 1:
            raise PermanentError(
                "max_apps_per_employer must be at least 1",
                details={"max_apps_per_employer": self.max_apps_per_employer},
            )
        if self.is_recurring_submit and self.mode != AutoApplyMode.AUTO_APPLY_ELIGIBLE:
            raise PermanentError(
                "is_recurring_submit requires AUTO_APPLY_ELIGIBLE mode",
                details={"mode": self.mode, "is_recurring_submit": self.is_recurring_submit},
            )

    @property
    def is_active(self) -> bool:
        """A policy is active as long as it has not been revoked."""
        return self.revoked_at is None

    @property
    def allows_auto_submit(self) -> bool:
        """Whether unattended auto-submit is authorized."""
        return (
            self.is_active
            and self.mode == AutoApplyMode.AUTO_APPLY_ELIGIBLE
            and self.is_recurring_submit
            and self.confirmed_at is not None
        )


@dataclass(frozen=True, slots=True)
class PolicyRecord:
    """The stored record of an automation policy version."""

    id: str
    candidate_id: CandidateId
    mode: AutoApplyMode
    roles: tuple[str, ...]
    locations: tuple[str, ...]
    seniority_levels: tuple[str, ...]
    remote_types: tuple[str, ...]
    source_allowlist: tuple[str, ...]
    excluded_domains: tuple[str, ...]
    excluded_companies: tuple[str, ...]
    min_fit_score: int
    salary_unknown_policy: SalaryUnknownPolicy
    max_apps_per_run: int
    max_apps_per_day: int
    max_apps_per_week: int
    max_apps_per_employer: int
    schedule: str | None
    is_recurring_submit: bool
    policy_version: int
    confirmed_at: datetime
    revoked_at: datetime | None
    created_at: datetime
    updated_at: datetime

    @property
    def is_active(self) -> bool:
        return self.revoked_at is None

    @property
    def allows_auto_submit(self) -> bool:
        return (
            self.is_active
            and self.mode == AutoApplyMode.AUTO_APPLY_ELIGIBLE
            and self.is_recurring_submit
        )
