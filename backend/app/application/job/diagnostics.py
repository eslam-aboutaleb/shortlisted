"""Bounded, truthful explanations of empty and partial search outcomes."""

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any


def search_diagnostics(
    *,
    jobs: Sequence[Any],
    excluded: Sequence[dict[str, Any]],
    source_health: Mapping[str, Any],
    sources_queried: int,
    fetched: int = 0,
    filtered: int = 0,
    errors: Sequence[Any] = (),
) -> dict[str, Any]:
    sources = []
    for name, raw in sorted(source_health.items()):
        status = raw.get("last_fetch_status", "unknown")
        reason = str(raw.get("last_error") or "").lower()
        kind = (
            "timed_out"
            if any(word in reason for word in ("timeout", "deadline", "budget exceeded"))
            else "unavailable"
            if status == "unavailable"
            else "failed"
            if status == "failed"
            else "ok"
            if status == "ok"
            else "not_queried"
        )
        sources.append({"source": name, "status": kind, "fetched": raw.get("fetched_count", 0)})
    failures = sum(source["status"] in {"failed", "timed_out", "unavailable"} for source in sources)
    if jobs:
        outcome = "partial_results" if failures or errors else "matches_found"
    elif errors or any(source["status"] in {"failed", "timed_out"} for source in sources):
        outcome = "source_failure"
    elif sources_queried == 0:
        outcome = "source_unavailable"
    elif excluded or filtered:
        outcome = "all_excluded"
    else:
        outcome = "no_matches"
    reasons = Counter(str(reason) for job in excluded for reason in job.get("excluded_reasons", []))
    return {
        "outcome": outcome,
        "matches": len(jobs),
        "excluded_inspected": len(excluded),
        "fetched_observations": fetched,
        "filtered_before_inspection": filtered,
        "exclusion_reasons": dict(reasons.most_common(20)),
        "sources": sources[:40],
        "coverage": "observed_results_only",
        "is_personal_fit_score": False,
    }
