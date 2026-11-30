"""Deduplication (spec §13).

Two postings are the same job when their
fingerprints agree — the fingerprint already
canonicalizes URLs, so the same posting with
different UTM parameters collapses onto one
identity. The first occurrence wins; every later
copy is recorded as a dropped duplicate with the
fingerprint that matched.

After exact identity comes judgment. A similar
title at the same company is a *candidate*
duplicate: it is reported with both job ids and
a similarity score, and it is never silently
dropped, because a fuzzy match is a hypothesis,
not an identity. Different companies never merge,
whatever their titles.

The whole pass is deterministic: the input order
is the output order, and the similarity comes
from `difflib.SequenceMatcher` over normalized
titles, so the same input always yields the same
result.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Final

from app.domain.common.text_norm import TextNormalizer
from app.domain.job.canonical_keys import canonical_role_key, source_rank
from app.domain.job.company import company_key
from app.domain.job.job import Job

#: The similarity at which a same-company title pair
#: becomes a candidate duplicate. Calibrated so
#: "Senior AI Engineer" and "Senior AI Software
#: Engineer" (0.80) are candidates while "Senior AI
#: Engineer" and "AI Engineer" (0.76) are not.
DEFAULT_FUZZY_THRESHOLD: Final[float] = 0.8

_NORMALIZER = TextNormalizer()


@dataclass(frozen=True, slots=True)
class Duplicate:
    """An exact duplicate: dropped, with the proof."""

    kept: Job
    dropped: Job
    fingerprint: str


@dataclass(frozen=True, slots=True)
class FuzzyMatch:
    """A probable duplicate, flagged for review.

    Both ids are carried so the candidate can be
    logged and shown to the user; the job itself is
    never removed by a fuzzy match.
    """

    kept: Job
    candidate: Job
    similarity: float


@dataclass(frozen=True, slots=True)
class DedupResult:
    """The outcome of one deduplication pass."""

    unique: tuple[Job, ...]
    exact_duplicates: tuple[Duplicate, ...]
    fuzzy_candidates: tuple[FuzzyMatch, ...]


def dedup(
    jobs: Iterable[Job],
    *,
    fuzzy_threshold: float = DEFAULT_FUZZY_THRESHOLD,
) -> DedupResult:
    """Deduplicate `jobs`: exact first, then fuzzy candidates.

    Exact duplicates are dropped (first occurrence
    kept). Fuzzy matches — the same company with a
    similar title — are reported as candidates and
    kept.
    """
    unique: list[Job] = []
    exact: list[Duplicate] = []
    seen: dict[str, Job] = {}
    for job in jobs:
        first = seen.get(job.fingerprint)
        if first is None:
            seen[job.fingerprint] = job
            unique.append(job)
        else:
            exact.append(Duplicate(kept=first, dropped=job, fingerprint=job.fingerprint))

    unique = _collapse_same_role(unique, exact)
    fuzzy = _fuzzy_candidates(unique, fuzzy_threshold)
    return DedupResult(
        unique=tuple(unique),
        exact_duplicates=tuple(exact),
        fuzzy_candidates=fuzzy,
    )


def _role_key(job: Job) -> str | None:
    """The cross-source identity of a posting, or None when it names too little."""
    if not job.company.strip() or not job.title.strip():
        return None
    place = job.location[0] if job.location else ""
    return canonical_role_key(job.company, job.title, job.remote_type.value, place)


def _collapse_same_role(unique: list[Job], exact: list[Duplicate]) -> list[Job]:
    """One posting per role across sources: the better source's copy survives.

    Only copies from different sources collapse; two postings from one source
    stay apart and are left to the fuzzy pass. A copy from the employer's own
    board replaces an aggregator's copy at the aggregator's position; otherwise
    the first copy stays. Dropped copies are recorded with the role key.
    """
    slots: dict[str, int] = {}
    result: list[Job | None] = []
    for job in unique:
        key = _role_key(job)
        slot = slots.get(key) if key is not None else None
        current = result[slot] if slot is not None else None
        if current is None or current.source == job.source:
            if key is not None:
                slots.setdefault(key, len(result))
            result.append(job)
        elif slot is not None and source_rank(job.source) < source_rank(current.source):
            result[slot] = job
            exact.append(Duplicate(kept=job, dropped=current, fingerprint=key or ""))
        else:
            exact.append(Duplicate(kept=current, dropped=job, fingerprint=key or ""))
    return [job for job in result if job is not None]


def _fuzzy_candidates(
    unique: list[Job],
    threshold: float,
) -> tuple[FuzzyMatch, ...]:
    """Every same-company title pair at or above `threshold`.

    Compared pair by pair, so a single-company board is quadratic in its
    postings. Two things keep that affordable: each title is folded once
    instead of once per pair, and a cheap length bound refuses a pair
    before the expensive comparison runs.
    """
    candidates: list[FuzzyMatch] = []
    prepared = tuple(
        (job, company_key(job.company), _normalized_title(job.title)) for job in unique
    )
    for index, (kept, kept_company, kept_title) in enumerate(prepared):
        if not kept_company or not kept_title:
            continue
        for candidate, other_company, other_title in prepared[index + 1 :]:
            if other_company != kept_company:
                continue
            if not other_title:
                continue
            if not _lengths_allow(kept_title, other_title, threshold):
                # The pair cannot reach the threshold however similar it
                # looks, so it is never compared.
                continue
            similarity = SequenceMatcher(None, kept_title, other_title).ratio()
            if similarity >= threshold:
                candidates.append(
                    FuzzyMatch(
                        kept=kept,
                        candidate=candidate,
                        similarity=similarity,
                    )
                )
    return tuple(candidates)


def _lengths_allow(left: str, right: str, threshold: float) -> bool:
    """Whether two titles could possibly reach `threshold`.

    `SequenceMatcher.ratio()` is `2 * matches / (len(left) + len(right))`
    and `matches` can never exceed the shorter title's length, so this
    bound is exact rather than a heuristic: a pair it refuses is a pair
    the matcher would have refused too, so the fuzzy result is unchanged
    by skipping it.
    """
    total = len(left) + len(right)
    if total == 0:
        return False
    return 2 * min(len(left), len(right)) / total >= threshold


def _normalized_title(title: str) -> str:
    """The title as one normalized string."""
    return " ".join(_NORMALIZER.tokens(title))


__all__ = [
    "DEFAULT_FUZZY_THRESHOLD",
    "DedupResult",
    "Duplicate",
    "FuzzyMatch",
    "dedup",
]
