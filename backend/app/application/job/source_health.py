"""Per-run observed coverage; configuration alone never attests to source health."""

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from app.domain.job.job import Job


def observed_source_health(
    *,
    jobs: Sequence[Job],
    checked: Sequence[Job],
    queried: Sequence[str],
    failed: Sequence[str],
    unavailable: Sequence[str],
    now: datetime,
    previous: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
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
        }
    return result
