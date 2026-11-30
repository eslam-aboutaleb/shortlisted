"""Search matrix expansion (spec §66).

The matrix turns a role list into the concrete
searches the pipeline runs: every included role,
expanded by its aliases, crossed with every
configured location, becomes one `JobQuery` and one
persisted `search_matrix_entries` row. The matrix is
returned as data — the caller can inspect it, persist
it, and show it in the UI — and a user-edited alias
always wins over a built-in one.

Role families classify each role for the matrix's
`role_family` column (the same keyword families the
resume matcher uses). A role that matches no family
falls back to `general`, so every row is classified.

Every query carries the plain `SearchLimits.discover`
cap, never a widened one: the matrix does not know
which source will answer it, and only the search loop
knows whether that source may be asked for more.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from app.domain.common.money import SalaryPeriod
from app.domain.common.text_norm import TextNormalizer
from app.domain.job.country_names import country_name
from app.domain.job.salary import (
    DEFAULT_PERIOD_ASSUMPTIONS,
    PeriodAssumptions,
)
from app.domain.job_search.preferences import (
    MAX_DISCOVER,
    RemoteScope,
    SearchPreferences,
)
from app.domain.ports import JobQuery

#: Role families as keyword sets, mirroring the
#: resume matcher's families. A token belongs to at
#: most one family; ambiguous tokens stay out so a
#: family match is a real signal.
ROLE_FAMILIES: Final[dict[str, frozenset[str]]] = {
    "backend": frozenset(
        {
            "backend",
            "server",
            "api",
            "database",
            "sql",
            "python",
            "java",
            "kotlin",
            "go",
            "rust",
            "node",
            "microservice",
            "microservices",
            "rest",
            "graphql",
            "cache",
            "queue",
        }
    ),
    "frontend": frozenset(
        {
            "frontend",
            "front",
            "ui",
            "ux",
            "javascript",
            "typescript",
            "react",
            "vue",
            "angular",
            "css",
            "html",
            "design",
            "accessibility",
            "responsive",
        }
    ),
    "data": frozenset(
        {
            "data",
            "analytics",
            "analyst",
            "ml",
            "machine",
            "learning",
            "ai",
            "pipeline",
            "etl",
            "warehouse",
            "statistics",
            "statistical",
            "model",
            "models",
        }
    ),
    "devops": frozenset(
        {
            "devops",
            "infrastructure",
            "infra",
            "cloud",
            "kubernetes",
            "docker",
            "ci",
            "cd",
            "deploy",
            "deployment",
            "terraform",
            "sre",
            "monitoring",
            "observability",
            "linux",
        }
    ),
    "mobile": frozenset(
        {
            "mobile",
            "ios",
            "android",
            "swift",
            "kotlin",
            "flutter",
            "react-native",
            "xamarin",
            "app",
        }
    ),
    "security": frozenset(
        {
            "security",
            "appsec",
            "infosec",
            "cyber",
            "cybersecurity",
            "pentest",
            "penetration",
            "vulnerability",
            "threat",
            "iam",
            "cryptography",
            "soc",
        }
    ),
    "qa": frozenset(
        {
            "qa",
            "quality",
            "test",
            "testing",
            "tester",
            "sdet",
            "automation",
            "regression",
        }
    ),
    "design": frozenset(
        {
            "design",
            "designer",
            "ux",
            "ui",
            "figma",
            "prototype",
            "prototyping",
            "wireframe",
            "usability",
        }
    ),
    "product": frozenset(
        {
            "product",
            "pm",
            "owner",
            "roadmap",
            "discovery",
            "stakeholder",
            "stakeholders",
        }
    ),
}

#: The family of a role that matches no keyword set.
GENERAL_FAMILY: Final[str] = "general"

#: Built-in aliases: canonical role (case-folded) to
#: alternative search terms. A user's `role_aliases`
#: entry for the same term replaces the built-in
#: label, so the user's spelling always wins.
DEFAULT_ROLE_ALIASES: Final[dict[str, tuple[str, ...]]] = {
    "software engineer": ("swe", "software dev"),
    "software developer": ("swe", "software engineer"),
    "backend engineer": ("backend developer",),
    "backend developer": ("backend engineer",),
    "frontend engineer": ("frontend developer",),
    "frontend developer": ("frontend engineer",),
    "full stack engineer": ("full-stack developer",),
    "data scientist": ("ml engineer", "machine learning engineer"),
    "ml engineer": ("data scientist", "machine learning engineer"),
    "machine learning engineer": ("ml engineer", "data scientist"),
    "devops engineer": ("site reliability engineer", "sre"),
    "site reliability engineer": ("devops engineer", "sre"),
}

#: How several floors in one currency combine.
CURRENCY_FLOOR_MODE: Final[str] = "MAX"

#: Scopes that ask for remote work. `SITE_ONLY` is the opposite
#: request and `UNKNOWN` is no request, so neither may set the query's
#: `remote_only` flag: an on-site-only candidate would otherwise have
#: every source asked for remote postings that the hard filters then
#: reject.
_REMOTE_SCOPES: Final[frozenset[RemoteScope]] = frozenset(
    {RemoteScope.GLOBAL, RemoteScope.COUNTRY, RemoteScope.REGION}
)

#: The currencies the matrix persists floors for.
_FLOOR_CURRENCIES: Final[tuple[str, ...]] = ("EGP", "USD")

_NORMALIZER = TextNormalizer()


@dataclass(frozen=True, slots=True)
class SearchTerm:
    """One search keyword for a role, and its display label."""

    alias: str
    label: str


@dataclass(frozen=True, slots=True)
class SearchMatrixEntry:
    """One cell of the matrix: one query, one persisted row.

    The fields mirror the `search_matrix_entries`
    columns so a row can be persisted without
    translation, plus the `query` the cell sends to
    sources and the role/alias it came from.
    """

    role: str
    role_family: str
    seniority: str
    alias: str
    label: str
    locations: tuple[str, ...]
    remote_only: bool
    keywords: tuple[str, ...]
    excluded_companies: tuple[str, ...]
    min_salary_egp_annual: int | None
    min_salary_usd_annual: int | None
    currency_floor_mode: str
    is_active: bool
    max_applications: int | None
    query: JobQuery

    def to_dict(self) -> dict[str, Any]:
        """The persisted shape of this entry."""
        return {
            "role": self.role,
            "role_family": self.role_family,
            "seniority": self.seniority,
            "locations": list(self.locations),
            "remote_only": self.remote_only,
            "keywords": list(self.keywords),
            "excluded_companies": list(self.excluded_companies),
            "min_salary_egp_annual": self.min_salary_egp_annual,
            "min_salary_usd_annual": self.min_salary_usd_annual,
            "currency_floor_mode": self.currency_floor_mode,
            "is_active": self.is_active,
            "max_applications": self.max_applications,
        }


@dataclass(frozen=True, slots=True)
class SearchMatrix:
    """The expanded matrix: inspectable data, not hidden state."""

    entries: tuple[SearchMatrixEntry, ...]

    @property
    def queries(self) -> tuple[JobQuery, ...]:
        """The queries the pipeline sends to sources."""
        return tuple(entry.query for entry in self.entries)

    def to_dicts(self) -> tuple[dict[str, Any], ...]:
        """The persisted shape of every entry."""
        return tuple(entry.to_dict() for entry in self.entries)


def fetch_limit(discover: int, factor: float, *, overfetch: bool) -> int:
    """The per-source limit one query is actually sent with.

    `discover` is the cap the matrix put in every query's `limit`, and
    `factor` is `SearchLimits.overfetch_factor`. A source for which
    `overfetch` holds may be asked for `factor` times as many
    postings; every other source keeps `discover` exactly, because a
    billed page is a billed page — widening that request multiplies
    the bill and changes nothing about what the candidate sees.

    The widened figure rounds *up*, so a 1.4x factor over a cap of 50
    asks for 70 postings and never 69: rounding down would quietly
    give back part of the widening the candidate asked for. It is then
    held under `MAX_DISCOVER`, so even the loosest saved
    configuration has a hard ceiling on what one source is asked for.

    The product is rounded to six decimals before it is rounded up
    because binary floating point cannot represent most decimal
    fractions, and the error runs *upward* in the cases that matter:
    `50 * 1.1` is `55.00000000000001`, and rounding that up unchanged
    would ask for 56 every time the candidate's own factor says 55. Six
    decimals is far finer than any factor a candidate may save
    (`MAX_OVERFETCH_FACTOR` is 2.0, and the UI steps in tenths) and far
    coarser than the noise.
    """
    if not overfetch or factor <= 1.0:
        return discover
    widened = math.ceil(round(discover * factor, 6))
    return min(MAX_DISCOVER, widened)


def expand(prefs: SearchPreferences, *, since: datetime | None = None) -> SearchMatrix:
    """Expand `prefs` into the search matrix (spec §66).

    Every included role contributes itself plus its
    aliases (user-edited labels win), and every term
    is crossed with every configured location. With no
    locations the term searches the country the candidate chose, or
    everywhere when they chose none, and with no roles the matrix is empty.
    """
    # The place a source is asked about is the candidate's own choice: the
    # locations they named, else the country they chose, else nothing. A code
    # on its own is not a place a board can search, so a country the table
    # does not know sends no place rather than a guess.
    chosen_country = country_name(prefs.eligibility_country)
    locations: tuple[str | None, ...] = prefs.locations or (
        (chosen_country,) if chosen_country else (None,)
    )
    remote_only = prefs.remote_scope in _REMOTE_SCOPES
    floors = _annualized_floors(prefs.salary_floors)
    excluded = prefs.excluded_companies.names

    entries: list[SearchMatrixEntry] = []
    for role in prefs.included_roles:
        family = _family_for(role)
        seniority = _NORMALIZER.detect_seniority(role).value
        for term in _terms_for(role, prefs.role_aliases):
            for location in locations:
                query = JobQuery(
                    keywords=(term.alias,),
                    location=location,
                    remote_only=remote_only,
                    # The plain cap, never the widened one: the matrix is
                    # source-agnostic, and only the search loop knows
                    # whether a given source may be asked for more.
                    limit=prefs.limits.discover,
                    since=since,
                    roles=(role,),
                    locations=prefs.locations,
                    remote_scope=prefs.remote_scope,
                )
                entries.append(
                    SearchMatrixEntry(
                        role=role,
                        role_family=family,
                        seniority=seniority,
                        alias=term.alias,
                        label=term.label,
                        locations=prefs.locations,
                        remote_only=remote_only,
                        keywords=(term.alias,),
                        excluded_companies=excluded,
                        min_salary_egp_annual=floors.get("EGP"),
                        min_salary_usd_annual=floors.get("USD"),
                        currency_floor_mode=CURRENCY_FLOOR_MODE,
                        is_active=True,
                        max_applications=prefs.limits.prepare,
                        query=query,
                    )
                )
    return SearchMatrix(tuple(entries))


def _terms_for(
    role: str,
    role_aliases: Mapping[str, str],
) -> tuple[SearchTerm, ...]:
    """The role plus its aliases; a user override wins."""
    key = role.casefold().strip()
    terms = [SearchTerm(alias=role, label=role)]
    defaults = DEFAULT_ROLE_ALIASES.get(key, ())
    for alias in defaults:
        label = role_aliases.get(alias, role)
        terms.append(SearchTerm(alias=alias, label=label))
    for alias, label in role_aliases.items():
        if alias in defaults:
            continue
        if label.casefold().strip() == key:
            terms.append(SearchTerm(alias=alias, label=label))
    return tuple(terms)


def _family_for(role: str) -> str:
    """The role family whose keywords the role's tokens hit."""
    tokens = frozenset(_NORMALIZER.tokens(role))
    for family, keywords in ROLE_FAMILIES.items():
        if tokens & keywords:
            return family
    return GENERAL_FAMILY


def _annualized_floors(
    salary_floors: Mapping[tuple[str, str], int],
    assumptions: PeriodAssumptions = DEFAULT_PERIOD_ASSUMPTIONS,
) -> dict[str, int]:
    """The maximum annual floor per persisted currency."""
    annual: dict[str, list[int]] = {currency: [] for currency in _FLOOR_CURRENCIES}
    for (currency, period), floor in salary_floors.items():
        if currency not in annual:
            continue
        try:
            cadence = SalaryPeriod(period)
        except ValueError:
            continue
        annual[currency].append(int(floor * assumptions.annual_multiplier(cadence)))
    return {currency: max(floors) for currency, floors in annual.items() if floors}


__all__ = [
    "CURRENCY_FLOOR_MODE",
    "DEFAULT_ROLE_ALIASES",
    "GENERAL_FAMILY",
    "ROLE_FAMILIES",
    "SearchMatrix",
    "SearchMatrixEntry",
    "SearchTerm",
    "expand",
    "fetch_limit",
]
