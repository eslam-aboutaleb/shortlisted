"""Keep discovering until enough qualifying jobs are found, within a budget.

One search pass is thin: it asks a few sources one question. This loop asks
again, rotating the question (role wording) and the sources (the search
tool reads at most five at a time), and stops when the target is met, the
rounds are spent or the time cap is reached. It reports every round, so the
caller can see what was tried and why it stopped. It decides nothing about
eligibility itself: a job qualifies only when the caller's own check says so.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

#: Role wordings tried after the caller's own query, widest last.
QUERY_VARIANTS: tuple[str, ...] = (
    "python engineer",
    "machine learning engineer",
    "AI engineer",
    "LLM engineer",
    "backend engineer python",
    "data engineer python",
    "software engineer",
)

SOURCE_GROUP_SIZE = 5
MAX_TARGET = 10

SearchFn = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
QualifyFn = Callable[[dict[str, Any]], Awaitable[bool]]
ProgressFn = Callable[[dict[str, Any]], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class Round:
    query: str
    roles: tuple[str, ...]
    source_names: tuple[str, ...] | None


@dataclass(slots=True)
class LoopResult:
    jobs: list[dict[str, Any]]
    rounds: list[dict[str, Any]]
    target: int
    stopped_because: str
    errors: list[Any] = field(default_factory=list)
    sources_queried: int = 0
    source_health: dict[str, Any] = field(default_factory=dict)
    excluded_jobs: list[dict[str, Any]] = field(default_factory=list)
    fetched_observations: int = 0
    filtered_observations: int = 0

    @property
    def target_met(self) -> bool:
        return len(self.jobs) >= self.target


def plan_rounds(query: str, source_names: Sequence[str], *, max_rounds: int) -> list[Round]:
    """The rounds to try, in order: each wording over each group of sources."""
    wordings = [query, *(variant for variant in QUERY_VARIANTS if variant.lower() != query.lower())]
    names = list(dict.fromkeys(source_names))
    groups: list[tuple[str, ...] | None] = (
        [tuple(names[i : i + SOURCE_GROUP_SIZE]) for i in range(0, len(names), SOURCE_GROUP_SIZE)]
        if names
        else [None]
    )
    rounds = [
        Round(query=wording, roles=(wording,), source_names=group)
        for wording in wordings
        for group in groups
    ]
    return rounds[: max(1, max_rounds)]


async def discover_until_target(  # noqa: PLR0915 - bounded round accounting and cancellation
    search: SearchFn,
    qualifies: QualifyFn,
    *,
    base_args: dict[str, Any],
    source_names: Sequence[str],
    target: int,
    max_rounds: int = 8,
    time_cap_seconds: float = 480.0,
    progress: ProgressFn | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> LoopResult:
    """Run rounds until `target` jobs qualify, or the budget ends."""
    target = min(max(target, 1), MAX_TARGET)
    started = clock()
    plan = plan_rounds(str(base_args["query"]), source_names, max_rounds=max_rounds)
    kept: dict[str, dict[str, Any]] = {}
    seen: set[str] = set()
    log: list[dict[str, Any]] = []
    errors: list[Any] = []
    queried = 0
    health: dict[str, Any] = {}
    excluded: dict[str, dict[str, Any]] = {}
    fetched = filtered = 0
    stopped = "rounds_spent"
    for index, step in enumerate(plan, start=1):
        if clock() - started >= time_cap_seconds:
            stopped = "time_cap"
            break
        args = {**base_args, "query": step.query, "roles": list(step.roles)}
        if step.source_names is not None:
            args["source_names"] = list(step.source_names)
        else:
            args.pop("source_names", None)
        try:
            async with asyncio.timeout(max(0.001, time_cap_seconds - (clock() - started))):
                result = await search(args)
        except TimeoutError:
            stopped = "time_cap"
            errors.append({"status": "timed_out", "round": index})
            break
        except Exception as exc:  # one failed round never ends the discovery
            log.append({"round": index, "query": step.query, "error": type(exc).__name__})
            errors.append({"status": "failed", "round": index, "error_type": type(exc).__name__})
            continue
        health.update(result.get("source_health") or {})
        for rejected in result.get("excluded_jobs") or []:
            excluded[str(rejected["id"])] = rejected
        diagnostic = result.get("diagnostics") or {}
        fetched += int(diagnostic.get("fetched_observations") or 0)
        filtered += int(diagnostic.get("filtered_before_inspection") or 0)
        queried += int(result.get("sources_queried") or 0)
        errors.extend(result.get("errors") or [])
        fresh = 0
        for item in result.get("jobs", []):
            key = str(item.get("id") or item.get("url"))
            if key in seen:
                continue
            seen.add(key)
            if await qualifies(item):
                kept[key] = item
                fresh += 1
        entry = {
            "round": index,
            "query": step.query,
            "sources": list(step.source_names) if step.source_names else "all",
            "seen": len(result.get("jobs", [])),
            "new_qualifying": fresh,
            "qualifying_total": len(kept),
        }
        log.append(entry)
        if progress is not None:
            await progress({"phase": "discovery", "target": target, **entry})
        if len(kept) >= target:
            stopped = "target_met"
            break
    return LoopResult(
        jobs=list(kept.values())[:target],
        rounds=log,
        target=target,
        stopped_because=stopped,
        errors=errors[:5],
        sources_queried=queried,
        source_health=health,
        excluded_jobs=list(excluded.values())[:20],
        fetched_observations=fetched,
        filtered_observations=filtered,
    )


#: Location words that put a remote role within reach of a candidate in Egypt.
OPEN_LOCATION_WORDS = (
    "global",
    "worldwide",
    "anywhere",
    "emea",
    "mena",
    "africa",
    "middle east",
    "egypt",
    "cairo",
    "international",
)
GENERIC_LOCATION_WORDS = ("remote", "hybrid", "fully", "work from home", "wfh")


REGIONS = (
    r"(?:the )?(?:us|u\.s\.|usa|united states|canada|north america|latam|"
    r"latin america|uk|united kingdom|europe)"
)
MUST_BE = r"(?:must|need to|required to) (?:be )?(?:located|based|reside|live|residing)"
EXCLUDES_EGYPT = re.compile(
    r"\b(?:excluding|except|not available in|not open to|unable to hire in)\b"
    r"[^.\n]{0,80}\b(?:egypt|mena|africa|middle east)\b"
)
#: Wording in a posting that shuts a candidate in Egypt out.
CLOSED_PATTERNS = (
    re.compile(rf"\b{REGIONS}[- ]only\b"),
    re.compile(rf"\b{MUST_BE} (?:in|within) {REGIONS}\b"),
    re.compile(rf"\b{REGIONS}[- ]based (?:candidates|applicants|only)\b"),
    re.compile(
        r"\bauthori[sz]ed to work in (?:the )?(?:us|u\.s\.|united states|canada|uk)\b(?! or)"
    ),
    re.compile(r"\b(?:est|pst|cst|edt|pdt|et|pt) (?:working )?hours\b"),
    re.compile(r"\b[89]\s?(?:am)?\s?(?:-|to)\s?[56]\s?(?:pm)?\s?(?:est|pst|cst|et|pt)\b"),
    EXCLUDES_EGYPT,
)
OPEN_PATTERN = re.compile(
    r"\b(?:worldwide|global(?:ly)?|anywhere|work from anywhere|africa|emea|egypt|cairo)\b"
)


def description_shuts_egypt_out(text: str) -> bool:
    """True when the posting's own words close the role to Egypt.

    A role that says it hires worldwide or names Egypt/Africa/EMEA stays open
    unless the same text also excludes those places.
    """
    lowered = text.lower()
    closed = any(pattern.search(lowered) for pattern in CLOSED_PATTERNS)
    if not closed:
        return False
    return bool(EXCLUDES_EGYPT.search(lowered)) or not OPEN_PATTERN.search(lowered)


def open_to_remote_candidate(
    item: dict[str, Any],
    *,
    country: str | None = None,
    remote_only: bool = False,
) -> bool:
    """Whether a role passes the candidate's OWN location choices.

    Nothing here is a default. With no choices made the role is open: the
    tool filters nothing the candidate did not ask it to filter.

    * `remote_only` is the candidate's choice to see remote roles only; an
      on-site role is then not open.
    * `country` is the residence country the candidate chose to be matched
      against. A role whose location is tied to another country, or whose
      text shuts that country out, is then not open. A role that names no
      place stays open: nothing says the country is excluded.

    The wording rules for Egypt are tuned and kept for `EG`; any other
    country goes through the shared residence-eligibility assessment.
    """
    if remote_only and str(item.get("remote_type", "")).upper() == "ONSITE":
        return False
    if not country:
        return True
    description = str(item.get("description") or "")
    places = ", ".join(str(place) for place in item.get("location") or [])
    if re.search(r"\bonly\b", places, re.I):
        description = f"{places}. {description}"
    # Source location/HQ labels are not residence restrictions for remote work.
    # The shared assessor handles explicit restrictions and contradictory prose.
    if str(item.get("remote_type", "")).upper() in {"ONSITE", "HYBRID"}:
        places = ", ".join(str(place) for place in item.get("location") or [])
        if places:
            description = f"Must reside in {places}. {description}"
    return not _closed_to(description, country)


def _closed_to(text: str, country: str) -> bool:
    from app.domain.job.remote_eligibility import (
        EligibilityStatus,
        assess_remote_eligibility,
    )

    verdict = assess_remote_eligibility(
        text,
        candidate_country=country,
        posting_url="",
        observed_at=datetime.now(UTC),
        source_name="discovery",
        verified=True,
    )
    return verdict.status is EligibilityStatus.INELIGIBLE
