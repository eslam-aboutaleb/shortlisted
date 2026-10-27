"""Filter the whole owned job stream before cutting a visible page.

Text/remote predicates run in the repository. Salary comparisons use the same
injected policy as discovery, and candidate exclusions precede FX requests.
"""

from dataclasses import dataclass

from app.application.job.eligibility import listing_remote_evidence
from app.application.job.filters import CompanyExclusionFilter
from app.application.job.salary_comparison import (
    CachedFX,
    SalaryComparison,
    SalaryComparisonPolicy,
    compare_salary,
)
from app.domain.common.clock import Clock
from app.domain.common.ids import CandidateId
from app.domain.common.pagination import Cursor, Page
from app.domain.common.text_norm import JobStatus
from app.domain.job.interest import NotInterestedRepository
from app.domain.job.remote_eligibility import EligibilityPolicy, RemoteEligibilityEvidence
from app.domain.job_search.preferences import SearchPreferences
from app.domain.ports import JobRecord, JobRepository


@dataclass(frozen=True)
class ListedJobs:
    page: Page[JobRecord]
    comparisons: dict[str, SalaryComparison]
    eligibility: dict[str, RemoteEligibilityEvidence]


async def list_filtered_jobs(
    *,
    jobs: JobRepository,
    interests: NotInterestedRepository,
    candidate_id: CandidateId,
    preferences: SearchPreferences | None,
    status: JobStatus | None,
    source: str | None,
    search: str,
    remote_type: str | None,
    position: Cursor | None,
    limit: int,
    salary: SalaryComparisonPolicy | None,
    fx: CachedFX,
    clock: Clock,
    eligibility_country: str | None = None,
    eligibility_policy: EligibilityPolicy = EligibilityPolicy.ALLOW_UNKNOWN_FOR_REVIEW,
) -> ListedJobs:
    found: list[JobRecord] = []
    comparisons: dict[str, SalaryComparison] = {}
    eligibility: dict[str, RemoteEligibilityEvidence] = {}
    excluded = (
        CompanyExclusionFilter(
            preferences.excluded_companies.names, mode=preferences.excluded_companies.mode
        )
        if preferences
        else None
    )
    while True:
        raw = await jobs.list_for_candidate(
            candidate_id=candidate_id,
            status=status,
            source=source,
            search=search,
            remote_type=remote_type,
            cursor=position,
            limit=100,
        )
        marked = await interests.marked_job_ids(candidate_id, [item.id for item in raw.items])
        for record in raw.items:
            if record.id in marked or (excluded and not excluded.allows_company(record.company)):
                continue
            geographic = record.raw_source_data.get("agent_listing_evidence", {}).get(
                "geographic_eligibility", {}
            )
            if eligibility_country:
                residence = listing_remote_evidence(
                    record, country=eligibility_country, now=clock.now()
                )
                if not eligibility_policy.accepts(residence):
                    continue
                eligibility[str(record.id)] = residence
            elif geographic.get("state") == "excluded":
                continue
            if salary:
                comparison = await compare_salary(
                    record.salary, salary, fx=fx, clock=clock, salary_kind=record.salary_kind
                )
                if not comparison.accepted:
                    continue
                comparisons[str(record.id)] = comparison
            found.append(record)
            if len(found) > limit:
                last = found[limit - 1]
                return ListedJobs(
                    Page(
                        items=found[:limit],
                        has_more=True,
                        next_cursor=Cursor(
                            created_at=last.discovered_at, entity_id=str(last.id)
                        ).encode(),
                    ),
                    comparisons,
                    eligibility,
                )
        if not raw.has_more or not raw.next_cursor:
            return ListedJobs(
                Page(items=found, has_more=False, next_cursor=None), comparisons, eligibility
            )
        position = Cursor.decode(raw.next_cursor)
