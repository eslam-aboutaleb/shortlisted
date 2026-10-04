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

    fuzzy = _fuzzy_candidates(unique, fuzzy_threshold)
    return DedupResult(
        unique=tuple(unique),
        exact_duplicates=tuple(exact),
        fuzzy_candidates=fuzzy,
    )


def _fuzzy_candidates(
    unique: list[Job],
    threshold: float,
) -> tuple[FuzzyMatch, ...]:
    """Every same-company title pair at or above `threshold`."""
    candidates: list[FuzzyMatch] = []
    for index, kept in enumerate(unique):
        kept_company = company_key(kept.company)
        if not kept_company:
            continue
        kept_title = _normalized_title(kept.title)
        if not kept_title:
            continue
        for candidate in unique[index + 1 :]:
            if company_key(candidate.company) != kept_company:
                continue
            other_title = _normalized_title(candidate.title)
            if not other_title:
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
