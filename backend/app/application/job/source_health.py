"""Per-run observed coverage; configuration alone never attests to source health."""

import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from app.domain.job.job import Job

MIN_JOBS_TO_JUDGE = 3
_ENTITY = re.compile(r"&(?:[a-z]+|#\d+);", re.IGNORECASE)
_TAG = re.compile(r"</?[a-z][^>]*>", re.IGNORECASE)


def field_problems(jobs: Sequence[Job]) -> list[str]:
    """Signs that a source's parser is half broken, read from what it returned.

    A scraper that breaks on a markup change still answers, so the failure
    shows as missing or garbled fields, not as an error. Too few jobs are
    too little evidence to judge.
    """
    if len(jobs) < MIN_JOBS_TO_JUDGE:
        return []
    problems: list[str] = []
    if all(not job.company.strip() for job in jobs):
        problems.append("no company on any job")
    if any(not job.title.strip() for job in jobs):
        problems.append("empty titles")
    if any(_ENTITY.search(job.title) for job in jobs):
        problems.append("undecoded entities in titles")
    if any(_TAG.search(job.title) for job in jobs):
        problems.append("HTML fragments in titles")
    if any(not job.job_url.strip() for job in jobs):
        problems.append("jobs without a url")
    return problems


def observed_source_health(
    *,
    jobs: Sequence[Job],
    checked: Sequence[Job],
    queried: Sequence[str],
    failed: Sequence[str],
    unavailable: Sequence[str],
    now: datetime,
    previous: Mapping[str, Any],
    reasons: Mapping[str, str] | None = None,
) -> dict[str, dict[str, Any]]:
    """What this run observed of each source.

    A source that failed keeps the reason it gave. The classified error is the
    only thing that tells a transient refusal (a block or a timeout, which the
    next run may not see) from a broken parser (which it will), and a status
    of `failed` with no reason leaves the next reader guessing which.
    """
    names = set(queried) | set(failed) | set(unavailable) | set(previous)
    result = {}
    for name in sorted(names):
        raw = [job for job in jobs if job.source == name]
        details = [job for job in checked if job.source == name]
        prior = previous.get(name, {})
        status = (
            "failed"
            if name in failed
            else "unavailable"
            if name in unavailable
            else "ok"
            if name in queried
            else "not_queried"
        )
        success = now.isoformat() if status == "ok" else prior.get("last_successful_fetch")
        verified = [
            job
            for job in details
            if job.raw_source_data.get("agent_listing_evidence", {}).get("status") == "refreshed"
        ]
        geographic = [
            job
            for job in verified
            if job.raw_source_data["agent_listing_evidence"]
            .get("remote_eligibility", {})
            .get("location_scope")
            != "unknown"
        ]
        result[name] = {
            "source": name,
            "last_fetch_status": status,
            "observed_at": now.isoformat(),
            "last_successful_fetch": success,
            "fetched_count": len(raw),
            "checked_count": len(details),
            "failed_count": len(details) - len(verified) + int(status == "failed"),
            "duplicate_ratio": 1 - len({job.fingerprint for job in raw}) / len(raw) if raw else 0,
            "verified_geographic_scope_count": len(geographic),
            "coverage": "observed_results_only",
            "configured_is_coverage": False,
            "field_problems": field_problems(raw),
            "last_error": (reasons or {}).get(name) if status == "failed" else None,
        }
    return result
