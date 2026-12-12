"""Hard filters over the `Job` entity (spec §67).

Each filter is a composable `Specification`: a predicate
with a machine-readable rejection code. `HardFilterChain`
composes them in the spec §67 order — freshness, company
exclusion, employment type, location and remote scope,
seniority floor, minimum experience, required
technologies, included-role relevance, complexity ceiling —
and reports every
reason a job was rejected, so the UI can answer "why
was this excluded" without guessing. The sponsorship
policy is composed last, and is the one filter that is
inert unless the candidate asked for it.

The filters are deliberately deterministic and
conservative: an unknown value (`posted_at`, seniority,
remote type, …) never satisfies a filter, because a
constraint that cannot be verified must not silently
pass. Empty preference fields mean "no constraint".
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Final

from app.domain.common.clock import Clock, ensure_utc
from app.domain.common.text_norm import Seniority, TextNormalizer
from app.domain.job.company import (
    CompanyRegistry,
    MatchMode,
    company_key,
)
from app.domain.job.job import (
    EmploymentType as JobEmploymentType,
)
from app.domain.job.job import (
    Job,
    RemoteType,
)
from app.domain.job_search.preferences import (
    CompanyMatchMode,
    Complexity,
    EmploymentType,
    RemoteScope,
    SearchPreferences,
    SponsorshipPolicy,
)
from app.domain.job_search.sponsorship import SponsorshipTier, analyze_sponsorship
from app.domain.resume.selection import _ROLE_FAMILIES


class FilterReason(StrEnum):
    """Machine-readable rejection codes (spec §67)."""

    STALE_POSTING = "stale_posting"
    FUTURE_POSTING = "future_posting"
    EXCLUDED_COMPANY = "excluded_company"
    EMPLOYMENT_TYPE_MISMATCH = "employment_type_mismatch"
    LOCATION_OUT_OF_SCOPE = "location_out_of_scope"
    WORKPLACE_NOT_OFFERED = "workplace_not_offered"
    SENIORITY_BELOW_FLOOR = "seniority_below_floor"
    EXPERIENCE_BELOW_MINIMUM = "experience_below_minimum"
    MISSING_TECHNOLOGY = "missing_technology"
    OUTSIDE_INCLUDED_ROLES = "outside_included_roles"
    COMPLEXITY_ABOVE_CEILING = "complexity_above_ceiling"
    SPONSORSHIP_REFUSED = "sponsorship_refused"


#: How far ahead of the clock a posting may be dated and still count as
#: fresh. Clock skew between a source and this process is seconds or
#: minutes; a lead larger than this is a mis-parsed or re-used date.
FUTURE_TOLERANCE: Final[timedelta] = timedelta(days=1)


class Specification(ABC):
    """A composable predicate over the `Job` entity."""

    @property
    @abstractmethod
    def reason(self) -> str:
        """The machine-readable code carried by a rejection."""

    def reason_for(self, job: Job) -> str:
        """The code carried by *this* job's rejection.

        The static `reason` by default; a filter that can tell two
        failures apart — freshness tells a stale posting from a
        future-dated one — narrows it here.
        """
        del job
        return self.reason

    @abstractmethod
    def is_satisfied_by(self, job: Job) -> bool:
        """Whether `job` survives this filter."""


@dataclass(frozen=True)
class FreshnessFilter(Specification):
    """Postings older than `max_age_days` are skipped.

    A posting without a `posted_at` cannot be verified
    fresh, so it is rejected — an unknown age is not a
    young age. A naive date (a JSON-LD `datePosted` such
    as "2024-05-30") is coerced to UTC rather than
    subtracted: the coercion assumption — that a naive
    date is already UTC — is what every source's
    `datePosted` means, and letting a `TypeError` escape
    here would abort the whole cycle over one malformed
    posting.

    A posting dated well ahead of the clock is refused
    too: the only innocent explanation is clock skew, so
    a small lead is tolerated as freshness and a large
    one is reported rather than accepted blindly.
    """

    max_age_days: int
    clock: Clock

    @property
    def reason(self) -> str:
        return FilterReason.STALE_POSTING

    def reason_for(self, job: Job) -> str:
        if job.posted_at is None:
            return self.reason
        age = self.clock.now() - ensure_utc(job.posted_at)
        if age < -FUTURE_TOLERANCE:
            return FilterReason.FUTURE_POSTING
        return self.reason

    def is_satisfied_by(self, job: Job) -> bool:
        if job.posted_at is None:
            return False
        age = self.clock.now() - ensure_utc(job.posted_at)
        if age < -FUTURE_TOLERANCE:
            return False
        return age <= timedelta(days=self.max_age_days)


@dataclass(frozen=True)
class CompanyExclusionFilter(Specification):
    """The company deny-list (spec §67).

    Normalized company identity always matches, so
    "Acme" excludes "Acme Inc." whatever the mode. The
    mode adds looser string matching on top: `SUBSTRING`
    matches a name inside a longer one, `REGEX` treats
    each name as a pattern. When a `CompanyRegistry` and
    a relation are injected, exclusion extends through
    corporate ownership: `PARENT` also excludes
    subsidiaries of an excluded company, `SUBSIDIARY`
    also excludes its parents.
    """

    names: tuple[str, ...]
    mode: CompanyMatchMode = CompanyMatchMode.EXACT
    registry: CompanyRegistry | None = None
    relation: MatchMode | None = None

    @property
    def reason(self) -> str:
        return FilterReason.EXCLUDED_COMPANY

    def is_satisfied_by(self, job: Job) -> bool:
        return self.allows_company(job.company)

    def allows_company(self, company: str) -> bool:
        return not any(self._excludes(name, company) for name in self.names)

    def _excludes(self, name: str, company: str) -> bool:
        if company_key(company) == company_key(name):
            return True
        if self._string_match(name, company):
            return True
        return self._relation_match(name, company)

    def _string_match(self, name: str, company: str) -> bool:
        if self.mode is CompanyMatchMode.SUBSTRING:
            return _contains(company, name)
        if self.mode is CompanyMatchMode.REGEX:
            return re.search(name, company, re.IGNORECASE) is not None
        return company.strip() == name.strip()

    def _relation_match(self, name: str, company: str) -> bool:
        if self.registry is None or self.relation is None:
            return False
        if self.relation is MatchMode.PARENT:
            return self.registry.matches(name, company, mode=MatchMode.PARENT)
        if self.relation is MatchMode.SUBSIDIARY:
            return self.registry.matches(company, name, mode=MatchMode.PARENT)
        return False


#: Preference employment types map onto the job entity's
#: types. `UNKNOWN` maps to nothing — an unknown preference
#: type never satisfies a filter — and the job entity's
#: `OTHER` is not expressible in preferences, so it is
#: rejected whenever any type is listed.
_EMPLOYMENT_TYPES: Final[dict[EmploymentType, JobEmploymentType]] = {
    EmploymentType.FULL_TIME: JobEmploymentType.FULL_TIME,
    EmploymentType.PART_TIME: JobEmploymentType.PART_TIME,
    EmploymentType.CONTRACT: JobEmploymentType.CONTRACT,
    EmploymentType.FREELANCE: JobEmploymentType.FREELANCE,
    EmploymentType.INTERNSHIP: JobEmploymentType.INTERNSHIP,
    EmploymentType.TEMPORARY: JobEmploymentType.TEMPORARY,
}


@dataclass(frozen=True)
class EmploymentTypeFilter(Specification):
    """Only the listed employment types survive."""

    employment_types: tuple[EmploymentType, ...]

    @property
    def reason(self) -> str:
        return FilterReason.EMPLOYMENT_TYPE_MISMATCH

    def is_satisfied_by(self, job: Job) -> bool:
        if not self.employment_types:
            return True
        allowed = frozenset(
            _EMPLOYMENT_TYPES[item] for item in self.employment_types if item in _EMPLOYMENT_TYPES
        )
        return job.employment_type in allowed


#: Location strings that mean "not tied to any geography":
#: a remote job carrying only these is worldwide remote.
_WORLDWIDE_MARKERS: Final[frozenset[str]] = frozenset(
    {"remote", "worldwide", "world", "anywhere", "global"}
)


@dataclass(frozen=True)
class LocationFilter(Specification):
    """Location and remote-scope matching (spec §67).

    The preference's `remote_scope` is the geographic
    reach the candidate requires of *remote* work, and a
    remote job's reach is read from its location: a job
    whose location is empty or only worldwide markers is
    worldwide remote and satisfies every scope; a job
    naming a geography is restricted to it. A restricted
    remote job therefore does **not** match a
    `GLOBAL`-only preference — the candidate asked for
    worldwide reach — while it matches a `COUNTRY` or
    `REGION` preference when the named geography overlaps
    one of the candidate's locations.

    On-site and hybrid jobs are matched by location
    against the candidate's locations. Free-text overlap
    (equality or containment either way) is the whole
    matcher: there is no geocoder, so "Cairo" matches
    "Cairo, Egypt" but not "Egypt" alone.
    """

    locations: tuple[str, ...]
    remote_scope: RemoteScope
    include_worldwide_remote: bool = True

    @property
    def reason(self) -> str:
        return FilterReason.LOCATION_OUT_OF_SCOPE

    def is_satisfied_by(self, job: Job) -> bool:
        if (
            not self.locations
            and self.remote_scope is RemoteScope.UNKNOWN
            and self.include_worldwide_remote
        ):
            return True
        if job.remote_type is RemoteType.UNKNOWN:
            return False
        if self.remote_scope is RemoteScope.SITE_ONLY and job.remote_type in (
            RemoteType.REMOTE,
            RemoteType.HYBRID,
        ):
            # An on-site-only preference is not answered by remote work,
            # whatever the posting's location says. Checked before the
            # location matcher, which would otherwise let a worldwide
            # remote posting through on its location alone.
            return False
        if job.remote_type is RemoteType.REMOTE:
            return self._remote_job_in_scope(job)
        if not self.locations:
            return True
        return _location_matches(
            job.location,
            self.locations,
            exact=self.remote_scope is RemoteScope.SITE_ONLY,
        )

    def _remote_job_in_scope(self, job: Job) -> bool:
        from app.domain.job.remote_eligibility import assess_remote_eligibility

        reach = assess_remote_eligibility(
            job.description,
            candidate_country=None,
            posting_url=job.job_url,
            observed_at=datetime.min.replace(tzinfo=UTC),
            source_name=job.source,
            verified=False,
        )
        if reach.location_scope == "worldwide":
            # The separate residence gate still checks exclusions/restrictions.
            return self.include_worldwide_remote
        return self._remote_in_scope(job.location)

    def _remote_in_scope(self, location: tuple[str, ...]) -> bool:
        if _is_worldwide(location):
            return self.include_worldwide_remote
        if self.remote_scope is RemoteScope.GLOBAL:
            return False
        if not self.locations:
            return False
        return _location_matches(
            location,
            self.locations,
            exact=self.remote_scope is RemoteScope.SITE_ONLY,
        )


@dataclass(frozen=True)
class WorkplaceFilter(Specification):
    """The arrangements the candidate will work in: remote, hybrid, on-site.

    `workplace_types` is a set, not a floor: a candidate happy anywhere
    leaves it empty and no job is rejected on arrangement, while one who
    wants remote work only keeps exactly the postings offering it. An
    `UNKNOWN` arrangement never satisfies the set, for the same reason it
    never satisfies a scope - a posting that does not say where the work
    happens has not answered the question the candidate asked - and it is
    dropped with its own reason rather than counted as a location miss.
    """

    workplace_types: tuple[RemoteType, ...]

    @property
    def reason(self) -> str:
        return FilterReason.WORKPLACE_NOT_OFFERED

    def is_satisfied_by(self, job: Job) -> bool:
        if not self.workplace_types:
            return True
        if job.remote_type is RemoteType.UNKNOWN:
            return False
        return job.remote_type in self.workplace_types


@dataclass(frozen=True)
class SeniorityFilter(Specification):
    """The seniority floor: the lowest listed level.

    A job survives when its seniority is at or above
    the floor (the lowest rank among the listed
    levels). An unknown seniority never satisfies the
    floor.
    """

    seniority_levels: tuple[Seniority, ...]

    @property
    def reason(self) -> str:
        return FilterReason.SENIORITY_BELOW_FLOOR

    def is_satisfied_by(self, job: Job) -> bool:
        if not self.seniority_levels:
            return True
        floor = min(self.seniority_levels, key=lambda level: level.rank)
        return job.seniority.at_least(floor)


#: Experience requirements are read from the title, the
#: description and the requirements. The strongest stated
#: requirement governs, so "2+ years Python, 5+ years
#: backend" is a five-year minimum.
_YEARS_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(\d+)\+?\s*\byears?\b",
    re.IGNORECASE,
)
_MONTHS_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(\d+)\+?\s*\bmonths?\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ExperienceFilter(Specification):
    """The minimum years of experience a posting must require.

    A posting that *states* a requirement below the floor is rejected.
    A posting that states nothing cannot be judged against the floor,
    and a floor that cannot be checked must not silently reject the
    posting: a listing with no description at all would otherwise be
    filtered out by a preference it never contradicted. Silence is a
    gap to surface, not a veto.
    """

    min_experience_years: int

    @property
    def reason(self) -> str:
        return FilterReason.EXPERIENCE_BELOW_MINIMUM

    def is_satisfied_by(self, job: Job) -> bool:
        if self.min_experience_years <= 0:
            return True
        stated = _stated_minimum_years(job)
        if stated <= 0:
            return True
        return stated >= self.min_experience_years


#: The normalizer is stateless, so one instance is shared.
_NORMALIZER = TextNormalizer()


@dataclass(frozen=True)
class TechnologyFilter(Specification):
    """Every required technology must appear in the posting.

    Matching is token-based after normalization, so "Java"
    does not match "JavaScript" — a false positive would
    let an unqualified posting through. Multi-word
    technologies match a contiguous token sequence.

    The corpus is the description plus the skills and
    requirement lines: a board that returns a bare
    description carries its technologies there, and an
    empty corpus would reject a posting for a technology
    it names.
    """

    technologies: tuple[str, ...]

    @property
    def reason(self) -> str:
        return FilterReason.MISSING_TECHNOLOGY

    def is_satisfied_by(self, job: Job) -> bool:
        if not self.technologies:
            return True
        corpus = _technology_corpus(job)
        return all(_mentions(technology, corpus) for technology in self.technologies)


@dataclass(frozen=True)
class IncludedRoleFilter(Specification):
    """The posting must be plausibly one of the included roles.

    A source without server-side query support returns its whole
    board, and ranking alone cannot repair that: without this gate
    every fresh, well-located posting is kept no matter how far from
    the search it is ("WordPress Developer" saved by an "AI engineer"
    search).

    A posting passes when its title or skills share at least one
    normalized token with an included role, or when both sides land
    in the same role family, so "machine learning" passes an "ml"
    search. Matching is token-based, never substring: "ai" does not
    match "SCAILE". The corpus is the title and skills - the role a
    posting *is*, not a word that happens to appear in its body.
    Inert when no roles are included, matching the chain's "empty
    preference is no constraint" rule.
    """

    included_roles: tuple[str, ...]

    @property
    def reason(self) -> str:
        return FilterReason.OUTSIDE_INCLUDED_ROLES

    def is_satisfied_by(self, job: Job) -> bool:
        if not self.included_roles:
            return True
        wanted = _role_tokens(self.included_roles)
        posting = _role_tokens((job.title, *job.skills))
        return bool(wanted & posting or _role_families(wanted) & _role_families(posting))


#: Complexity signals, most severe first: a posting
#: carrying any marker of a band is that band. A posting
#: with no signal is `MODERATE` — the middle band — so a
#: `SIMPLE` ceiling is selective and a `MODERATE` ceiling
#: is the default posture.
_COMPLEXITY_MARKERS: Final[tuple[tuple[Complexity, tuple[str, ...]], ...]] = (
    (
        Complexity.COMPLEX,
        (
            "system design",
            "distributed",
            "architecture",
            "microservice",
            "scalab",
            "high availability",
            "coding challenge",
            "take-home",
            "whiteboard",
            "assessment",
            "video interview",
        ),
    ),
    (
        Complexity.SIMPLE,
        ("simple", "straightforward", "basic", "trivial", "one-off", "script"),
    ),
)


#: Complexity ordering. The `Complexity` vocabulary
#: carries no rank of its own, so the ceiling
#: comparison uses this explicit ordering.
_COMPLEXITY_RANK: Final[dict[Complexity, int]] = {
    Complexity.SIMPLE: 1,
    Complexity.MODERATE: 2,
    Complexity.COMPLEX: 3,
    Complexity.UNKNOWN: 0,
}


@dataclass(frozen=True)
class ComplexityFilter(Specification):
    """The complexity ceiling caps how involved the work is."""

    complexity_ceiling: Complexity

    @property
    def reason(self) -> str:
        return FilterReason.COMPLEXITY_ABOVE_CEILING

    def is_satisfied_by(self, job: Job) -> bool:
        if self.complexity_ceiling is Complexity.UNKNOWN:
            return True
        inferred = _infer_complexity(job)
        return _COMPLEXITY_RANK[inferred] <= _COMPLEXITY_RANK[self.complexity_ceiling]


@dataclass(frozen=True)
class SponsorshipFilter(Specification):
    """The candidate's work-authorization sponsorship policy.

    The tier is read deterministically from the posting's own text
    (`domain/job_search/sponsorship.py`): an explicit offer, an
    explicit refusal, or silence.

    Two of the three policies filter nothing. `IGNORE` is the
    behaviour a run had before this filter existed, and `PREFER`
    asks for the signal without a veto — the tier still reaches the
    `red_flags` scoring dimension, where a refusal is a red flag
    rather than a rejection.

    `REQUIRE` filters out every posting that does not sponsor,
    silence included: a candidate who needs sponsorship is not
    served by a posting that might not offer it, and a floor that
    cannot be checked must not silently pass the ones that
    contradict it. Silence is therefore a refusal here and only
    here — it is the candidate's own answer to "sponsors or not",
    not a default this filter invented.

    `enabled` is the deployment-level switch for the stage; off is
    identical to every candidate answering `IGNORE`.
    """

    policy: SponsorshipPolicy = SponsorshipPolicy.IGNORE
    enabled: bool = True

    @property
    def reason(self) -> str:
        return FilterReason.SPONSORSHIP_REFUSED

    def is_satisfied_by(self, job: Job) -> bool:
        if not self.enabled or self.policy is not SponsorshipPolicy.REQUIRE:
            return True
        return analyze_sponsorship(job).tier is SponsorshipTier.OFFER


@dataclass(frozen=True)
class Rejection:
    """A job the chain rejected, with every reason why."""

    job: Job
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class HardFilterChain:
    """The composed hard-filter chain (spec §67 order).

    The clock is injected for freshness; the company
    registry and relation extend company exclusion through
    parent/subsidiary ownership when provided.
    """

    clock: Clock
    company_registry: CompanyRegistry | None = None
    company_relation: MatchMode | None = None
    #: Deployment switch for the sponsorship stage, read from settings.
    #: Defaults to on because the stage is inert on its own: with the
    #: default `IGNORE` policy nothing is filtered either way.
    sponsorship_signals_enabled: bool = True

    def apply(
        self,
        jobs: Iterable[Job],
        prefs: SearchPreferences,
    ) -> tuple[tuple[Job, ...], tuple[Rejection, ...]]:
        """Split `jobs` into survivors and rejections.

        A job survives only when every specification is
        satisfied; otherwise it is rejected with one
        machine-readable reason per failed filter, in the
        spec §67 order.
        """
        specifications = self.specifications(prefs)
        kept: list[Job] = []
        rejected: list[Rejection] = []
        for job in jobs:
            reasons = tuple(
                specification.reason_for(job)
                for specification in specifications
                if not specification.is_satisfied_by(job)
            )
            if reasons:
                rejected.append(Rejection(job, reasons))
            else:
                kept.append(job)
        return tuple(kept), tuple(rejected)

    def specifications(
        self,
        prefs: SearchPreferences,
    ) -> tuple[Specification, ...]:
        """The specifications, in the spec §67 order."""
        return (
            FreshnessFilter(prefs.max_age_days, clock=self.clock),
            CompanyExclusionFilter(
                prefs.excluded_companies.names,
                mode=prefs.excluded_companies.mode,
                registry=self.company_registry,
                relation=self.company_relation,
            ),
            EmploymentTypeFilter(prefs.employment_types),
            LocationFilter(prefs.locations, prefs.remote_scope, prefs.include_worldwide_remote),
            WorkplaceFilter(prefs.workplace_types),
            SeniorityFilter(prefs.seniority_levels),
            ExperienceFilter(prefs.min_experience_years),
            TechnologyFilter(prefs.technologies),
            IncludedRoleFilter(prefs.included_roles),
            ComplexityFilter(prefs.complexity_ceiling),
            SponsorshipFilter(prefs.sponsorship_policy, enabled=self.sponsorship_signals_enabled),
        )


def _contains(haystack: str, needle: str) -> bool:
    left = haystack.casefold()
    right = needle.casefold()
    return right in left or left in right


def _is_worldwide(location: tuple[str, ...]) -> bool:
    return all(part.casefold().strip() in _WORLDWIDE_MARKERS for part in location)


def _location_matches(
    job_location: tuple[str, ...],
    candidate_locations: tuple[str, ...],
    *,
    exact: bool,
) -> bool:
    for job_part in job_location:
        for candidate_part in candidate_locations:
            if exact:
                if job_part.casefold().strip() == candidate_part.casefold().strip():
                    return True
            elif _contains(job_part, candidate_part):
                return True
    return False


def _stated_minimum_years(job: Job) -> int:
    """The strongest stated experience requirement, in years.

    `0` means nothing was stated anywhere — the title, the description
    and the requirement lines are all silent — which the experience
    filter treats as an unverifiable requirement rather than as a
    requirement of zero years.
    """
    text = " ".join((job.title, job.description, *job.requirements))
    years = [int(match.group(1)) for match in _YEARS_PATTERN.finditer(text)]
    years.extend(int(match.group(1)) // 12 for match in _MONTHS_PATTERN.finditer(text))
    return max(years, default=0)


def _role_tokens(values: Iterable[str]) -> frozenset[str]:
    """The normalized token set of role names or posting fields."""
    tokens: set[str] = set()
    for value in values:
        tokens.update(_NORMALIZER.tokens(value))
    return frozenset(tokens)


def _role_families(tokens: frozenset[str]) -> frozenset[str]:
    """The role families `tokens` touch, for synonym-level recall."""
    return frozenset(family for family, keywords in _ROLE_FAMILIES.items() if tokens & keywords)


def _technology_corpus(job: Job) -> tuple[str, ...]:
    """The posting's technology tokens, normalized."""
    text = " ".join((job.description, *job.skills, *job.requirements, *job.preferred_requirements))
    return tuple(_NORMALIZER.tokens(text))


def _mentions(technology: str, corpus: tuple[str, ...]) -> bool:
    """Whether `technology` appears in the token `corpus`."""
    wanted = tuple(_NORMALIZER.tokens(technology))
    if not wanted:
        return True
    if len(wanted) == 1:
        return wanted[0] in corpus
    span = len(wanted)
    return any(
        tuple(corpus[index : index + span]) == wanted for index in range(len(corpus) - span + 1)
    )


def _infer_complexity(job: Job) -> Complexity:
    """The posting's complexity, inferred from its text."""
    text = " ".join((job.title, job.description, *job.requirements)).casefold()
    for complexity, markers in _COMPLEXITY_MARKERS:
        if any(marker in text for marker in markers):
            return complexity
    return Complexity.MODERATE


__all__ = [
    "CompanyExclusionFilter",
    "ComplexityFilter",
    "EmploymentTypeFilter",
    "ExperienceFilter",
    "FilterReason",
    "FreshnessFilter",
    "HardFilterChain",
    "IncludedRoleFilter",
    "LocationFilter",
    "Rejection",
    "SeniorityFilter",
    "Specification",
    "SponsorshipFilter",
    "TechnologyFilter",
]
