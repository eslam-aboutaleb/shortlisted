"""Inspect and screen saved search results through shared owned application ports."""

import json
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from app.application.job.discovery_loop import open_to_remote_candidate
from app.application.job.interest import dismissed_job_ids
from app.application.job.records import job_to_record, record_to_job
from app.application.job.refresh import refresh_owned_listings
from app.application.job.search_review import review_search_listing
from app.application.matching.ranking import JobRanker
from app.application.settings.use_cases import get_settings
from app.domain.common.clock import SystemClock
from app.domain.common.ids import CandidateId
from app.domain.common.text_norm import stable_hash
from app.domain.job.job import Job
from app.domain.job_search.preferences import SearchPreferences
from app.domain.ports import FXRateProvider, JobSource, UnitOfWork


def remote_only_chosen(preferences: SearchPreferences) -> bool:
    """Whether the candidate chose to see remote roles only."""
    return {item.value for item in preferences.workplace_types} == {"REMOTE"}


def only_remote_open(
    jobs: tuple[Job, ...], *, country: str | None = None, remote_only: bool = False
) -> tuple[Job, ...]:
    """The jobs that pass the candidate's own location choices; no choice filters nothing."""
    return tuple(
        job
        for job in jobs
        if open_to_remote_candidate(
            {
                "remote_type": job.remote_type.value,
                "location": list(job.location),
                "description": job.description,
            },
            country=country,
            remote_only=remote_only,
        )
    )


async def inspect_search_results(
    candidates: tuple[Job, ...],
    *,
    preferences: SearchPreferences,
    country: str | None,
    candidate_id: CandidateId,
    sources: tuple[JobSource, ...],
    fx: FXRateProvider,
    uow_factory: Callable[[], UnitOfWork],
    uow: UnitOfWork,
    remote_open_only: bool = False,
    primary_families: frozenset[str] = frozenset(),
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    assert uow.repositories is not None
    if remote_open_only:
        # Only ten postings are inspected per pass. When the candidate chose a
        # residence country or remote-only, drop the roles those choices rule
        # out first so they do not use up those ten places.
        candidates = only_remote_open(
            candidates,
            country=country or preferences.eligibility_country,
            remote_only=remote_only_chosen(preferences),
        )
    selected = JobRanker.rank_by_query(
        candidates, preferences=preferences, primary_families=primary_families
    )[: min(preferences.limits.shortlist, 10)]
    records = []
    for entry in selected:
        record = await uow.repositories.jobs.get(entry.job.id, candidate_id=candidate_id)
        if record is not None:
            records.append(record)
    refreshed = await refresh_owned_listings(
        records,
        sources=sources,
        uow_factory=uow_factory,
        uow=uow,
        country=country,
        reuse_verified=True,
    )
    # Exclusions can change while source requests are in flight.
    current = await get_settings(uow=uow, candidate_id=candidate_id)
    policy = await uow.repositories.automation_policies.get_active(candidate_id)
    dismissed = await dismissed_job_ids(
        uow=uow, candidate_id=candidate_id, job_ids=(record.id for record in refreshed)
    )
    found: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    by_id = {record.id: record for record in refreshed}
    ranked = JobRanker.rank_by_query(
        [record_to_job(record) for record in refreshed],
        preferences=preferences,
        primary_families=primary_families,
    )
    for entry in ranked:
        job = entry.job
        review = await review_search_listing(
            job,
            preferences=preferences,
            current_preferences=current.preferences,
            policy=policy,
            fx=fx,
            clock=SystemClock(),
        )
        if job.id in dismissed:
            review = replace(review, reasons=(*review.reasons, "candidate_not_interested"))
        evidence = job.raw_source_data.get("agent_listing_evidence", {})
        explained = {
            "version": 1,
            "content_hash": stable_hash(job.description),
            "preferences_hash": stable_hash(json.dumps(preferences.to_dict(), sort_keys=True)),
            "settings_version": current.version,
            "policy_id": policy.id if policy else None,
            "policy_version": policy.policy_version if policy else None,
            "checked_at": evidence.get("checked_at"),
            "checks": review.checks,
            "excluded_reasons": list(review.reasons),
            "ranking": {
                "basis": "query_terms_then_recency",
                "reasons": list(entry.reasons),
                "title_matches": entry.in_title,
                "requirement_matches": list(entry.in_requirements),
                "primary_family": bool(entry.in_primary_family),
            },
        }
        await uow.repositories.jobs.save_listing_details(
            job_to_record(
                replace(
                    job, raw_source_data={**job.raw_source_data, "agent_search_review": explained}
                ),
                candidate_id=candidate_id,
                discovered_at=by_id[job.id].discovered_at,
            )
        )
        payload = {
            "id": str(job.id),
            "title": job.title,
            "company": job.company,
            "url": job.job_url,
            "location": list(job.location),
            "remote_type": getattr(job.remote_type, "value", str(job.remote_type)),
            "eligibility": "excluded" if review.reasons else "unknown",
            "salary": job.salary.to_dict() if job.salary else None,
            "evidence": {"url": job.job_url, "excerpt": evidence.get("excerpt", "")},
            "verification": review.checks,
            "ranking": explained["ranking"],
            "excluded_reasons": list(review.reasons),
        }
        (excluded if review.reasons else found).append(payload)
    return found, excluded
