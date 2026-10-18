"""Apply the existing exclusion rules at each application side-effect boundary."""

from urllib.parse import urlsplit

from app.application.job.filters import CompanyExclusionFilter
from app.domain.automation.policy import PolicyRecord
from app.domain.common.errors import NeedsUserActionError
from app.domain.job.job import Job
from app.domain.job_search.preferences import SearchPreferences


def enforce_listing_availability(job: Job) -> None:
    evidence = job.raw_source_data.get("agent_listing_evidence", {})
    if (
        evidence.get("status") in {"closed", "identity_changed"}
        or evidence.get("geographic_eligibility", {}).get("state") == "excluded"
    ):
        raise NeedsUserActionError(
            "The listing closed, changed identity or excludes the requested country; "
            "refresh its evidence before preparing or submitting"
        )


def enforce_exclusions(
    job: Job,
    *,
    preferences: SearchPreferences,
    policy: PolicyRecord | None,
) -> None:
    excluded = preferences.excluded_companies
    checks = [CompanyExclusionFilter(names=excluded.names, mode=excluded.mode)]
    if policy is not None:
        checks.append(CompanyExclusionFilter(names=policy.excluded_companies))
    if any(not check.is_satisfied_by(job) for check in checks):
        raise NeedsUserActionError("This employer is excluded by your current saved policy")
    if policy is not None:
        hosts = {urlsplit(url).hostname or "" for url in (job.job_url, job.apply_url or "")}
        for entry in policy.excluded_domains:
            domain = (
                ((urlsplit(entry).hostname or "") if "://" in entry else entry).lower().strip(". ")
            )
            if domain and any(host == domain or host.endswith("." + domain) for host in hosts):
                raise NeedsUserActionError(
                    "This employer domain is excluded by your current policy"
                )
