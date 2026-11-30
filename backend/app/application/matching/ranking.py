"""The final ranking (spec §68).

One weighted score per posting, assembled from the fit analysis, the
posting's own attributes and the candidate's saved preferences —
plus a human-readable reason for every term. The score is never
the only thing the user sees: a posting is ranked *because* of
stated reasons, and a posting that fails a hard constraint is not
ranked at all.

Design rules enforced here, not at call sites:

* **A component is 1.0, 0.0 or explicitly neutral.** When the
  candidate stated no preference for a dimension, the component
  is ``NEUTRAL`` rather than 0.0: penalising a posting for a
  preference the candidate never expressed would rank every
  posting down for the same reason.
* **A hard failure is a veto, not a deduction.** `required_match`
  is a component; `hard_failures` removes the posting from the
  list entirely.
* **Ordering is total and deterministic.** Weighted score, then
  newest `posted_at`, then fingerprint. An undated posting sorts
  after every dated one: an unknown date is not evidence of
  freshness.
* **Exploration is reproducible.** The nudge comes from the
  injected `RandomSource`, so a re-run with the same seed
  produces the same order.

The `FitScore` fields with no column of their own
(`hard_failures`, `required_match`, `preferred_match`), the
v2 five-dimension rubric and the component breakdown travel
inside `JobMatchRecord.components` — that JSONB column is their
designed home, so no migration is needed.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from app.domain.common.clock import Clock, RandomSource
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, JobId
from app.domain.common.money import SalaryPeriod
from app.domain.common.text_norm import KEYWORD_NORMALIZER
from app.domain.job.job import Job, RemoteType
from app.domain.job.salary import SalaryInfo
from app.domain.job_search.preferences import (
    CompanyMatchMode,
    SearchPreferences,
)
from app.domain.matching.fit_score import FitScore
from app.domain.matching.ports import JobMatchRecord, JobMatchRepository
from app.domain.resume.selection import _ROLE_FAMILIES

#: The score assigned to a component the candidate expressed no
#: preference about. Not 0.0: an unstated preference is not a
#: mismatch, and not 1.0 either: it is an unknown, and the
#: ranking must not reward a posting for a preference nobody
#: made.
NEUTRAL: Final[float] = 0.5

#: The extra weight a fully-overlapping technology match adds on
#: top of `required_match`. Deliberately able to exceed 1.0: the
#: component then reads as "the requirements are met *and* the
#: stated technologies line up", which is a stronger signal than
#: either part alone.
TECHNOLOGY_BONUS: Final[float] = 0.5

#: How far an exploration nudge can move a posting. Small on
#: purpose: exploration breaks ties between comparable postings,
#: it never promotes a weak one over a strong one.
MAX_EXPLORATION_BOOST: Final[float] = 0.01


#: The nine components of the weighted score, in the order they
#: are summed. Declared before `RankingWeights` because the
#: dataclass validates against it at construction.
_WEIGHT_NAMES: Final[tuple[str, ...]] = (
    "semantic_fit",
    "required_skills",
    "role_family",
    "seniority",
    "salary",
    "location",
    "freshness",
    "simplicity",
    "preferences",
)


@dataclass(frozen=True, slots=True)
class RankingWeights:
    """The nine components of the weighted score, and their weights.

    They sum to 1.0 so the weighted score stays on the same scale
    as its components. `required_skills` may exceed 1.0 (see
    `TECHNOLOGY_BONUS`), so the *total* can slightly exceed 1.0
    for a posting that satisfies every stated preference; the
    ordering is unaffected because every posting is scored the
    same way.
    """

    semantic_fit: float = 0.35
    required_skills: float = 0.20
    role_family: float = 0.10
    seniority: float = 0.05
    salary: float = 0.10
    location: float = 0.05
    freshness: float = 0.05
    simplicity: float = 0.05
    preferences: float = 0.05

    def __post_init__(self) -> None:
        for name in _WEIGHT_NAMES:
            value = getattr(self, name)
            if not math.isfinite(value) or value < 0:
                raise PermanentError(
                    f"ranking weight {name} must be a non-negative finite number, got {value}",
                    details={"field": name, "value": value},
                )

    @property
    def total(self) -> float:
        """The sum of every weight."""
        return float(sum(getattr(self, name) for name in _WEIGHT_NAMES))


#: The production weighting: semantic fit leads, and no single
#: hard constraint can outvote it.
DEFAULT_WEIGHTS: Final[RankingWeights] = RankingWeights()


@dataclass(frozen=True, slots=True)
class RankedJob:
    """One posting, its weighted score, and why it ranked where it did.

    `exploration_boost` is reported separately from
    `weighted_score` so a reviewer sees the honest score and the
    nudge that broke a tie, rather than one number that mixes
    the two.
    """

    job: Job
    weighted_score: float
    components: Mapping[str, float]
    reasons: tuple[str, ...]
    fit: FitScore
    exploration_boost: float = 0.0

    @property
    def order_key(self) -> float:
        """The score the ordering actually uses."""
        return self.weighted_score + self.exploration_boost


@dataclass(frozen=True, slots=True)
class QueryRankedJob:
    """An ordering by stated query terms and date, with no invented fit score."""

    job: Job
    matched_terms: tuple[str, ...]
    reasons: tuple[str, ...]
    in_title: int = 0
    in_requirements: tuple[str, ...] = ()
    in_primary_family: int = 0


class JobRanker:
    """Ranks analyzed postings and persists the result."""

    def __init__(
        self,
        *,
        clock: Clock,
        random_source: RandomSource,
        candidate_id: CandidateId,
        job_match_store: JobMatchRepository | None = None,
        weights: RankingWeights = DEFAULT_WEIGHTS,
        exploration: float = 0.0,
    ) -> None:
        if not math.isfinite(exploration) or exploration < 0:
            raise PermanentError(
                f"exploration must be a non-negative finite number, got {exploration}",
                details={"field": "exploration", "value": exploration},
            )
        self._clock = clock
        self._random = random_source
        self._candidate_id = candidate_id
        self._store = job_match_store
        self._weights = weights
        self._exploration = exploration

    @property
    def weights(self) -> RankingWeights:
        return self._weights

    @property
    def candidate_id(self) -> CandidateId:
        return self._candidate_id

    @staticmethod
    def rank_by_query(
        jobs: Sequence[Job],
        *,
        preferences: SearchPreferences,
        primary_families: frozenset[str] = frozenset(),
    ) -> list[QueryRankedJob]:
        wanted = _tokens((*preferences.included_roles, *preferences.technologies))
        entries = []
        for job in jobs:
            in_title = wanted & _tokens((job.title,))
            # What the posting's own requirements name, as opposed to what its
            # title says: a technology there is what makes a plain engineering
            # title a real match.
            in_requirements = tuple(sorted(wanted & _tokens((job.description, *job.skills))))
            # What the candidate says they are outranks what they merely can do:
            # an AI title sits above an infrastructure one that shares the same
            # query words, without changing which postings qualify at all.
            in_primary = (
                1 if primary_families and _families(_tokens((job.title,))) & primary_families else 0
            )
            matched = tuple(sorted(wanted & _tokens((job.title, job.description, *job.skills))))
            entries.append(
                QueryRankedJob(
                    job,
                    matched,
                    (
                        "Query terms: " + (", ".join(matched) if matched else "no literal matches"),
                        "Posted: " + (job.posted_at.isoformat() if job.posted_at else "unknown"),
                        "Personal fit has not been scored",
                    ),
                    in_title=len(in_title),
                    in_requirements=in_requirements,
                    in_primary_family=in_primary,
                )
            )
        return sorted(
            entries,
            key=lambda entry: (
                # The stated role family decides first: a long description that
                # happens to name every skill must not outrank the title the
                # candidate says they hold. Below that, a word in the title
                # says what the role is; a word in a description only says the
                # company mentions it.
                -entry.in_primary_family,
                -(3 * entry.in_title + len(entry.matched_terms)),
                -entry.job.posted_at.timestamp() if entry.job.posted_at else math.inf,
                entry.job.fingerprint,
            ),
        )

    async def rank(
        self,
        *,
        jobs: Sequence[Job],
        fits: Mapping[JobId, FitScore],
        preferences: SearchPreferences,
    ) -> list[RankedJob]:
        """Rank every rankable posting, best first.

        A posting is rankable only when it was analyzed at all
        (`confidence > 0`: the pre-screen did not prune it), the
        fit score is positive, and no hard constraint failed.
        Anything else is already vetoed, and a vetoed posting is
        absent from the list rather than ranked last.
        """
        ranked = [
            self._rank_one(job, fit, preferences)
            for job, fit in ((job, fits.get(job.id)) for job in jobs)
            if fit is not None and _is_rankable(fit)
        ]
        ranked.sort(key=_order_key)

        if self._exploration > 0:
            # Draw in a stable order so the nudge does not depend
            # on the caller's input order: the same postings with
            # the same seed always explore the same way.
            explored: list[RankedJob] = []
            for entry in ranked:
                boost = self._exploration * self._random.random() * MAX_EXPLORATION_BOOST
                explored.append(
                    RankedJob(
                        job=entry.job,
                        weighted_score=entry.weighted_score,
                        components=entry.components,
                        reasons=entry.reasons,
                        fit=entry.fit,
                        exploration_boost=boost,
                    )
                )
            ranked = explored
            ranked.sort(key=_order_key)

        if self._store is not None:
            for entry in ranked:
                await self._store.upsert(self._record(entry))
        return ranked

    # ------------------------------------------------------------------
    # One posting
    # ------------------------------------------------------------------

    def _rank_one(self, job: Job, fit: FitScore, preferences: SearchPreferences) -> RankedJob:
        """Score one posting and explain every term."""
        components: dict[str, float] = {
            "semantic_fit": fit.fit_score / 100.0,
            "required_skills": fit.required_match
            + TECHNOLOGY_BONUS * _technology_overlap(job, preferences),
            "role_family": _role_family_component(job, preferences),
            "seniority": _seniority_component(job, preferences),
            "salary": _salary_component(job, preferences),
            "location": _location_component(job, preferences),
            "freshness": _freshness_component(job, preferences, self._clock.now()),
            "simplicity": _simplicity_component(job),
            "preferences": _company_component(job, preferences),
        }
        weighted = sum(getattr(self._weights, name) * value for name, value in components.items())
        return RankedJob(
            job=job,
            weighted_score=weighted,
            components=components,
            reasons=_reasons(job, fit, components, preferences),
            fit=fit,
        )

    def _record(self, entry: RankedJob) -> JobMatchRecord:
        """The persistence projection of one ranked posting.

        The fields with no column of their own ride inside
        `components`, which is that column's designed purpose.
        The five-dimension rubric rides with them, as the
        analysis reported it: a stored match therefore reads
        back its own breakdown, and a reviewer can see which
        dimension cost the posting what.
        """
        return JobMatchRecord(
            candidate_id=self._candidate_id,
            job_id=entry.job.id,
            score=entry.fit.fit_score,
            weighted_score=entry.weighted_score,
            components={
                "hard_failures": list(entry.fit.hard_failures),
                "required_match": entry.fit.required_match,
                "preferred_match": entry.fit.preferred_match,
                "reasons": list(entry.reasons),
                "breakdown": dict(entry.components),
                "exploration_boost": entry.exploration_boost,
                "dimension_scores": [
                    dimension.to_dict() for dimension in entry.fit.dimension_scores
                ],
            },
            strengths=entry.fit.strengths,
            gaps=entry.fit.gaps,
            scored_at=self._clock.now(),
        )


def _order_key(entry: RankedJob) -> tuple[float, float, str]:
    """Total order: score desc, newest first, then fingerprint.

    An undated posting sorts after every dated one, so it is
    expressed as a timestamp of negative infinity.
    """
    posted = entry.job.posted_at
    newest_first = -posted.timestamp() if posted is not None else math.inf
    return (-entry.order_key, newest_first, entry.job.fingerprint)


def _is_rankable(fit: FitScore) -> bool:
    """Whether a fit analysis may be ranked at all."""
    return fit.confidence > 0 and fit.fit_score > 0 and not fit.hard_failures


# ---------------------------------------------------------------------------
# Components
# ---------------------------------------------------------------------------


def _technology_overlap(job: Job, preferences: SearchPreferences) -> float:
    """The fraction of the stated technologies the posting names."""
    wanted = _tokens(preferences.technologies)
    if not wanted:
        return 0.0
    named = _tokens(job.skills)
    return len(wanted & named) / len(wanted)


def _tokens(values: Sequence[str]) -> frozenset[str]:
    tokens: set[str] = set()
    for value in values:
        tokens.update(KEYWORD_NORMALIZER.tokens(value))
    return frozenset(tokens)


def _families(tokens: frozenset[str]) -> frozenset[str]:
    return frozenset(family for family, keywords in _ROLE_FAMILIES.items() if tokens & keywords)


def _role_family_component(job: Job, preferences: SearchPreferences) -> float:
    """Whether the posting is in a role family the candidate targets."""
    if not preferences.included_roles:
        return NEUTRAL
    posting = _tokens((job.title, *job.skills))
    wanted = _families(_tokens(preferences.included_roles))
    return 1.0 if _families(posting) & wanted else 0.0


def _seniority_component(job: Job, preferences: SearchPreferences) -> float:
    if not preferences.seniority_levels:
        return NEUTRAL
    return 1.0 if job.seniority in preferences.seniority_levels else 0.0


def _salary_component(job: Job, preferences: SearchPreferences) -> float:
    """Salary quality against the stated floors.

    An undisclosed salary scores 0.0 when a floor was stated:
    the candidate cannot verify the posting meets their minimum,
    and an unknown figure is not a pass. With no floor stated
    there is nothing to compare, so the component is neutral.
    """
    if not preferences.salary_floors:
        return NEUTRAL
    salary = job.salary
    if salary is None or not salary.is_known:
        return 0.0
    return _salary_against_floor(salary, preferences)


def _salary_against_floor(salary: SalaryInfo, preferences: SearchPreferences) -> float:
    """Score a disclosed salary against the floor that applies to it.

    Three outcomes, not two: a range that straddles the floor is
    neither a pass nor a failure, so it scores neutral rather
    than being rounded to whichever side the midpoint falls on.
    """
    floor = _floor_for(salary, preferences)
    if floor is None:
        return NEUTRAL
    low = _annual_amount(salary, SalaryPeriod.YEAR, minimum=True)
    high = _annual_amount(salary, SalaryPeriod.YEAR, minimum=False)
    if low is None and high is None:
        return 0.0
    low_value = low if low is not None else high
    high_value = high if high is not None else low
    if low_value is not None and low_value >= floor:
        return 1.0
    if high_value is not None and high_value < floor:
        return 0.0
    return NEUTRAL


def _floor_for(salary: SalaryInfo, preferences: SearchPreferences) -> float | None:
    """The floor that applies to this salary, or None when none does."""
    floors = preferences.salary_floors
    if not floors:
        return None
    currency = salary.original.currency
    period = salary.original.period
    if currency is not None:
        exact = floors.get((currency, period.value))
        if exact is not None:
            return float(exact)
    for (floor_currency, floor_period), floor in floors.items():
        if currency is not None and floor_currency != currency:
            continue
        if period is not SalaryPeriod.UNKNOWN and floor_period != period.value:
            continue
        return float(floor)
    return None


def _annual_amount(salary: SalaryInfo, target: SalaryPeriod, *, minimum: bool) -> float | None:
    """The posting's annual floor or ceiling, when it projects cleanly."""
    annual = salary.normalized.annual
    if annual is None:
        return None
    money = annual.min if minimum else annual.max
    if money is None:
        return None
    try:
        return float(money.annualize(target).amount)
    except PermanentError:
        return None


def _location_component(job: Job, preferences: SearchPreferences) -> float:
    """Whether the posting is somewhere the candidate will work.

    A remote posting satisfies any location preference: the
    candidate does not have to travel, so the location is not a
    reason to reject it.
    """
    if job.remote_type is RemoteType.REMOTE:
        return 1.0
    if not preferences.locations:
        return NEUTRAL
    wanted = {location.casefold() for location in preferences.locations}
    for location in job.location:
        candidate = location.casefold()
        if any(candidate in want or want in candidate for want in wanted):
            return 1.0
    return 0.0


def _freshness_component(job: Job, preferences: SearchPreferences, now: datetime) -> float:
    """How recently the posting appeared, decaying over the window."""
    posted = job.posted_at
    if posted is None:
        return 0.0
    age_days = (now - posted).total_seconds() / 86400.0
    if age_days <= 0:
        return 1.0
    window = float(preferences.max_age_days)
    if window <= 0:
        return 0.0
    if age_days >= window:
        return 0.0
    return 1.0 - age_days / window


def _simplicity_component(job: Job) -> float:
    """One-click apply is simpler; unknown is not assumed either way."""
    if job.easy_apply is None:
        return NEUTRAL
    return 1.0 if job.easy_apply else 0.0


def _company_component(job: Job, preferences: SearchPreferences) -> float:
    """Whether the employer is one the candidate follows."""
    filter_ = preferences.preferred_companies
    if not filter_.names:
        return NEUTRAL
    company = job.company_normalized.casefold()
    if not company:
        company = job.company.casefold()
    for name in filter_.names:
        if filter_.mode is CompanyMatchMode.EXACT:
            if company == name.casefold():
                return 1.0
        elif filter_.mode is CompanyMatchMode.REGEX:
            if re.search(name, company):
                return 1.0
        elif name.casefold() in company:
            return 1.0
    return 0.0


# ---------------------------------------------------------------------------
# Reasons
# ---------------------------------------------------------------------------


def _reasons(
    job: Job,
    fit: FitScore,
    components: Mapping[str, float],
    preferences: SearchPreferences,
) -> tuple[str, ...]:
    """Human-readable reasons for every term of the score.

    A term that cost the posting points is explained as plainly as
    one that earned it: the user has to be able to see why a
    posting ranked where it did, in both directions. Each
    component contributes through its own builder, so adding a
    component cannot quietly drop its explanation.
    """
    reasons = [
        f"fit score {fit.fit_score}/100 from the analysis",
        *(_evidence_reasons(fit)),
        f"required skills matched {components['required_skills']:.0%} of the posting",
        *_role_reasons(components["role_family"]),
        *_seniority_reasons(components["seniority"]),
        *_salary_reasons(job, components["salary"]),
        *_location_reasons(job, components["location"]),
        *_freshness_reasons(job, components["freshness"], preferences),
        *_simplicity_reasons(components["simplicity"]),
        *_company_reasons(components["preferences"]),
    ]
    return tuple(reasons)


def _evidence_reasons(fit: FitScore) -> tuple[str, ...]:
    """The strengths and gaps the analysis surfaced."""
    reasons: list[str] = []
    if fit.strengths:
        reasons.append(f"your experience matches: {', '.join(fit.strengths)}")
    if fit.gaps:
        reasons.append(f"gaps to close: {', '.join(fit.gaps)}")
    return tuple(reasons)


def _role_reasons(component: float) -> tuple[str, ...]:
    if component == 1.0:
        return ("the role is one of your target roles",)
    if component == 0.0:
        return ("the role is outside your target roles",)
    return ()


def _seniority_reasons(component: float) -> tuple[str, ...]:
    if component == 1.0:
        return ("the seniority level matches the ones you target",)
    if component == 0.0:
        return ("the seniority level is outside the ones you target",)
    return ()


def _salary_reasons(job: Job, component: float) -> tuple[str, ...]:
    """The salary reason.

    An undisclosed salary is called out separately from a salary
    that is genuinely too low: "we cannot check it" and "it is
    below your minimum" lead the candidate to different actions.
    """
    if component == 1.0:
        return ("the salary meets your minimum",)
    if component != 0.0:
        return ()
    if job.salary is None or not job.salary.is_known:
        return ("the posting does not disclose a salary to check against your minimum",)
    return ("salary below your minimum",)


def _location_reasons(job: Job, component: float) -> tuple[str, ...]:
    if component == 1.0:
        if job.remote_type is RemoteType.REMOTE:
            return ("it is remote work, so it suits any location preference",)
        return ("the location is one of your preferred locations",)
    if component == 0.0:
        return ("the location is outside your preferred locations",)
    return ()


def _freshness_reasons(
    job: Job, component: float, preferences: SearchPreferences
) -> tuple[str, ...]:
    posted = job.posted_at
    if posted is None:
        return ("the posting carries no date, so its freshness is unknown",)
    if component == 0.0:
        return (
            f"it was posted {posted.date().isoformat()}, past your "
            f"{preferences.max_age_days}-day window",
        )
    return (f"it was posted {posted.date().isoformat()}, recently",)


def _simplicity_reasons(component: float) -> tuple[str, ...]:
    if component == 1.0:
        return ("it accepts one-click apply",)
    if component == 0.0:
        return ("it requires a manual application",)
    return ()


def _company_reasons(component: float) -> tuple[str, ...]:
    if component == 1.0:
        return ("the employer is a company you follow",)
    if component == 0.0:
        return ("the employer is not one of the companies you follow",)
    return ()


__all__ = [
    "DEFAULT_WEIGHTS",
    "MAX_EXPLORATION_BOOST",
    "NEUTRAL",
    "TECHNOLOGY_BONUS",
    "JobRanker",
    "RankedJob",
    "RankingWeights",
]
