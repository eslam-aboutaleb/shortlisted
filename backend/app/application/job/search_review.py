"""Recheck refreshed search results through the existing filters and salary policy."""

import asyncio
from dataclasses import dataclass
from typing import Any

from app.application.application.policy import enforce_exclusions
from app.application.job.filters import FreshnessFilter, HardFilterChain
from app.domain.automation.policy import PolicyRecord
from app.domain.common.clock import Clock
from app.domain.common.errors import NeedsUserActionError
from app.domain.job.job import Job
from app.domain.job.salary_policy import SalaryOutcome, SalaryVerdict, evaluate
from app.domain.job_search.preferences import SearchPreferences
from app.domain.ports import FXRateProvider


@dataclass(frozen=True, slots=True)
class SearchReview:
    reasons: tuple[str, ...]
    checks: dict[str, Any]


async def review_search_listing(
    job: Job,
    *,
    preferences: SearchPreferences,
    current_preferences: SearchPreferences,
    policy: PolicyRecord | None,
    fx: FXRateProvider,
    clock: Clock,
) -> SearchReview:
    _, rejected = HardFilterChain(clock=clock).apply((job,), preferences)
    reasons = list(rejected[0].reasons) if rejected else []
    freshness = FreshnessFilter(preferences.max_age_days, clock=clock)
    recency = "within_saved_window" if freshness.is_satisfied_by(job) else "outside_saved_window"
    if job.posted_at is None:
        recency = "unknown"
        reasons = [
            "recency_unverified" if reason == freshness.reason else reason for reason in reasons
        ]
    try:
        enforce_exclusions(job, preferences=current_preferences, policy=policy)
    except NeedsUserActionError:
        reasons.append("current_employer_or_domain_exclusion")
    evidence = job.raw_source_data.get("agent_listing_evidence", {})
    if evidence.get("status") in {"closed", "identity_changed"}:
        reasons.append("listing_" + evidence["status"])
    geography = evidence.get("geographic_eligibility", {})
    if (
        preferences.eligibility_country
        and preferences.eligibility_policy.value == "STRICT_VERIFIED"
        and geography.get("state") != "confirmed"
    ):
        reasons.append("geographic_hiring_unverified")
    if geography.get("state") == "excluded":
        reasons.append("geographic_hiring_excluded")
    try:
        async with asyncio.timeout(1):
            salary = await evaluate(
                job.salary,
                preferences.salary_floors,
                preferences.require_disclosed_salary,
                fx,
                clock=clock,
            )
    except Exception:
        salary = SalaryVerdict(SalaryOutcome.SALARY_UNKNOWN, reasons=("Salary check unavailable",))
    if not salary.passes:
        reasons.append(
            "salary_below_saved_constraint"
            if job.salary and job.salary.is_known
            else "salary_disclosure_required"
        )
    return SearchReview(
        tuple(dict.fromkeys(reasons)),
        {
            "listing": evidence.get("status", "unknown"),
            "geographic_hiring": geography.get("state", "unknown"),
            "eligibility_country": geography.get("country"),
            "personal_work_authorization": "unknown",
            "requires_review": geography.get("state") != "confirmed",
            "salary": salary.outcome.value,
            "salary_reasons": list(salary.reasons),
            "application_availability": "unknown",
            "recency": recency,
            "fit": "unscored",
            "automatic_submission_authorized": False,
        },
    )
