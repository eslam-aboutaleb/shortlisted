"""Apply the existing exclusion rules at each application side-effect boundary."""

from urllib.parse import urlsplit

from app.application.job.eligibility import listing_remote_evidence
from app.application.job.filters import CompanyExclusionFilter
from app.application.job.records import job_to_record
from app.application.settings.use_cases import get_settings
from app.domain.automation.policy import PolicyRecord
from app.domain.common.clock import SystemClock
from app.domain.common.errors import NeedsUserActionError
from app.domain.common.ids import CandidateId
from app.domain.job.job import Job
from app.domain.job_search.preferences import SearchPreferences
from app.domain.ports import UnitOfWork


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


async def enforce_saved_exclusions(
    job: Job,
    *,
    candidate_id: CandidateId,
    uow: UnitOfWork,
) -> None:
    assert uow.repositories is not None
    saved = await get_settings(uow=uow, candidate_id=candidate_id)
    policy = await uow.repositories.automation_policies.get_active(candidate_id)
    enforce_exclusions(job, preferences=saved.preferences, policy=policy)
    if saved.preferences.eligibility_country:
        now = SystemClock().now()
        residence = listing_remote_evidence(
            job_to_record(job, candidate_id=candidate_id, discovered_at=now),
            country=saved.preferences.eligibility_country,
            now=now,
        )
        if not saved.preferences.eligibility_policy.accepts(residence):
            raise NeedsUserActionError(
                "Current residence policy blocks this listing; refresh and review its evidence",
                details={"remote_eligibility": residence.to_dict()},
            )
