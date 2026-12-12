"""Search preferences: the persisted, never-hard-coded search configuration.

Spec §56: every knob that influences which postings
the pipeline considers lives in this one value object. A call site
must never hard-code a limit, a floor or a filter; it reads the
candidate's saved ``SearchPreferences`` instead, so the configuration
is the single source of truth and survives a restart losslessly.

Design rules enforced here, not at call sites:

* **Immutable and self-validating.** Frozen dataclass; every field is
  checked in ``__post_init__`` and a bad configuration raises
  :class:`~app.domain.common.errors.PermanentError` with the offending
  field in ``details`` — at the boundary where it was written, not
  deep inside a run.
* **Safe defaults.** :meth:`SearchPreferences.defaults` is the only
  place a baseline configuration comes from.
* **Lossless serialization.** ``to_dict``/``from_dict`` (and the YAML
  pair) round-trip with no information loss, using only JSON-safe
  types: no datetime, no Decimal, no enum instances.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Final

from app.domain.common.errors import PermanentError
from app.domain.common.money import SalaryPeriod, validate_currency
from app.domain.common.text_norm import Seniority
from app.domain.job.remote_eligibility import ISO_COUNTRIES, EligibilityPolicy
from app.domain.job.workplace import RemoteType

#: Default per-cycle discovery budget.
DEFAULT_DISCOVER: Final[int] = 50
#: Default shortlist size.
DEFAULT_SHORTLIST: Final[int] = 25
#: Default number of applications prepared per cycle.
DEFAULT_PREPARE: Final[int] = 10
#: Default number of applications submitted per cycle.
DEFAULT_SUBMIT: Final[int] = 5
#: Hard upper bounds: a saved preference must never let one run away.
MAX_DISCOVER: Final[int] = 500
MAX_SHORTLIST: Final[int] = 200
MAX_PREPARE: Final[int] = 100
MAX_SUBMIT: Final[int] = 50
#: Default overfetch multiplier for zero-auth sources: one request's
#: worth, which is exactly the behaviour a run had before the option
#: existed, so a saved configuration that never heard of it is safe.
DEFAULT_OVERFETCH_FACTOR: Final[float] = 1.0
#: The multiplier's bounds. Below 1.0 the option would ask for fewer
#: postings than the candidate's own cap; above 2.0 it would widen one
#: query's fan-out past the point where the extra fetch pays for itself.
MIN_OVERFETCH_FACTOR: Final[float] = 1.0
MAX_OVERFETCH_FACTOR: Final[float] = 2.0
#: Default freshness window: postings older than this are skipped.
DEFAULT_MAX_AGE_DAYS: Final[int] = 7


class RemoteScope(StrEnum):
    """How far from the candidate's location a posting may be."""

    GLOBAL = "global"
    COUNTRY = "country"
    REGION = "region"
    SITE_ONLY = "site_only"
    UNKNOWN = "unknown"


class EmploymentType(StrEnum):
    """Kind of engagement. Adapters must map onto exactly one of these."""

    FULL_TIME = "full_time"
    PART_TIME = "part_time"
    CONTRACT = "contract"
    FREELANCE = "freelance"
    INTERNSHIP = "internship"
    TEMPORARY = "temporary"
    UNKNOWN = "unknown"


class Complexity(StrEnum):
    """How involved the work is; the ceiling caps what is considered."""

    SIMPLE = "simple"
    MODERATE = "moderate"
    COMPLEX = "complex"
    UNKNOWN = "unknown"


class CompanyMatchMode(StrEnum):
    """How a company name is matched against a posting's employer."""

    EXACT = "exact"
    SUBSTRING = "substring"
    REGEX = "regex"


class SponsorshipPolicy(StrEnum):
    """How a posting's work-authorization sponsorship stance is used.

    `IGNORE` is the default and the behaviour a run had before the
    option existed: the signal is not read and nothing is filtered.
    `REQUIRE` filters out every posting that does not sponsor —
    including the ones that say nothing, because a candidate who needs
    sponsorship is not served by a posting that might not offer it.
    `PREFER` filters nothing and only lets the signal speak: the tier
    reaches the `red_flags` scoring dimension as evidence, and a
    refusal there is a red flag rather than a veto.
    """

    IGNORE = "ignore"
    REQUIRE = "require"
    PREFER = "prefer"


def _coerce_member[T: StrEnum](value: str | T, enum_cls: type[T], field: str) -> T:
    """Accept an enum member, its value or its name; raise otherwise.

    Persisted configurations arrive as plain strings, so ``"country"``
    and ``"COUNTRY"`` must both resolve to ``RemoteScope.COUNTRY``.
    Anything unknown is a named error: guessing a member would silently
    change what the candidate asked for.
    """
    if isinstance(value, enum_cls):
        return value
    raw = str(value).strip()
    for member in enum_cls:
        if raw == member.value or raw.upper() == member.name:
            return member
    raise PermanentError(
        f"unknown {field}: {value!r}",
        details={
            "field": field,
            "value": raw,
            "allowed": [member.value for member in enum_cls],
        },
    )


def _string_tuple(value: Any, field: str) -> tuple[str, ...]:
    """Validate a list or tuple of non-blank strings, as a tuple."""
    if not isinstance(value, (list, tuple)):
        raise PermanentError(
            f"{field} must be a list of strings",
            details={"field": field, "type": type(value).__name__},
        )
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise PermanentError(
                f"{field} entries must be non-blank strings",
                details={"field": field, "entry": item},
            )
    return tuple(value)


def _string_mapping(value: Any, field: str) -> dict[str, str]:
    """Validate a mapping of strings to strings."""
    if not isinstance(value, Mapping):
        raise PermanentError(
            f"{field} must be a mapping of strings to strings",
            details={"field": field, "type": type(value).__name__},
        )
    for key, label in value.items():
        if not isinstance(key, str) or not isinstance(label, str):
            raise PermanentError(
                f"{field} must map strings to strings",
                details={"field": field, "key": key, "label": label},
            )
    return dict(value)


def _validated_int(
    value: Any,
    field: str,
    *,
    minimum: int,
    maximum: int | None = None,
) -> int:
    """Validate an integer within ``[minimum, maximum]``."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise PermanentError(
            f"{field} must be an integer",
            details={"field": field, "value": value, "type": type(value).__name__},
        )
    if value < minimum:
        raise PermanentError(
            f"{field} must not be below {minimum}, got {value}",
            details={"field": field, "value": value, "minimum": minimum},
        )
    if maximum is not None and value > maximum:
        raise PermanentError(
            f"{field} must not exceed {maximum}, got {value}",
            details={"field": field, "value": value, "maximum": maximum},
        )
    return value


def _validated_bool(value: Any, field: str) -> bool:
    """Validate a boolean. Reachable from JSON, where anything can appear."""
    if not isinstance(value, bool):
        raise PermanentError(
            f"{field} must be a boolean",
            details={"field": field, "value": value, "type": type(value).__name__},
        )
    return value


def _validated_float(
    value: Any,
    field: str,
    *,
    minimum: float,
    maximum: float | None = None,
) -> float:
    """Validate a finite number within ``[minimum, maximum]``.

    An `int` is accepted and coerced: a JSON round-trip stores ``1.0``
    as ``1``, and a configuration written that way is the same
    configuration. `bool` is not, because `True` is an `int` in Python
    and a multiplier written as a flag is a mistake.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PermanentError(
            f"{field} must be a number",
            details={"field": field, "value": value, "type": type(value).__name__},
        )
    number = float(value)
    if not math.isfinite(number):
        # NaN compares false against every bound, so it would sail
        # through a `< minimum` check and poison the arithmetic
        # downstream. It is refused here, where the error names the field.
        raise PermanentError(
            f"{field} must be a finite number",
            details={"field": field, "value": value},
        )
    if number < minimum:
        raise PermanentError(
            f"{field} must not be below {minimum}, got {value}",
            details={"field": field, "value": value, "minimum": minimum},
        )
    if maximum is not None and number > maximum:
        raise PermanentError(
            f"{field} must not exceed {maximum}, got {value}",
            details={"field": field, "value": value, "maximum": maximum},
        )
    return number


def _salary_floor_key(key: Any) -> tuple[str, str]:
    """Validate a ``(currency, period)`` salary floor key."""
    if not isinstance(key, tuple) or len(key) != 2:
        raise PermanentError(
            "salary floor keys must be (currency, period) pairs",
            details={"key": repr(key)},
        )
    return key


@dataclass(frozen=True, slots=True)
class CompanyFilter:
    """A company allow/deny list plus how the names are matched."""

    names: tuple[str, ...] = ()
    mode: CompanyMatchMode = CompanyMatchMode.SUBSTRING

    def __post_init__(self) -> None:
        object.__setattr__(self, "names", _string_tuple(self.names, "company names"))
        object.__setattr__(
            self, "mode", _coerce_member(self.mode, CompanyMatchMode, "company match mode")
        )
        if self.mode is CompanyMatchMode.REGEX:
            for name in self.names:
                try:
                    re.compile(name)
                except re.error as exc:
                    raise PermanentError(
                        f"invalid company regex {name!r}: {exc}",
                        details={"name": name, "mode": self.mode.value},
                    ) from exc

    def to_dict(self) -> dict[str, Any]:
        """A JSON-safe view: names as a list, mode as its value."""
        return {"names": list(self.names), "mode": self.mode.value}

    @classmethod
    def from_dict(cls, data: Any) -> CompanyFilter:
        """Rebuild from :meth:`to_dict` output; passes instances through."""
        if isinstance(data, CompanyFilter):
            return data
        if not isinstance(data, Mapping):
            raise PermanentError(
                "company filter must be a mapping with 'names' and 'mode'",
                details={"type": type(data).__name__},
            )
        return cls(
            names=_string_tuple(data.get("names", ()), "company names"),
            mode=data.get("mode", CompanyMatchMode.SUBSTRING.value),
        )


@dataclass(frozen=True, slots=True)
class SearchLimits:
    """Per-cycle budgets, each bounded so a single run cannot run away.

    `overfetch_factor` multiplies the discover cap for the sources that
    cost nothing per request, so a cycle that would otherwise deliver a
    short shortlist because a third of what it fetched was expired or
    duplicated fetches wider instead. It never *lowers* a threshold:
    the filters, the salary floor and the shortlist cap are applied to
    the extra postings exactly as they are to the first ones, and a
    source whose every page is a billed request keeps the plain cap.
    """

    discover: int = DEFAULT_DISCOVER
    shortlist: int = DEFAULT_SHORTLIST
    prepare: int = DEFAULT_PREPARE
    submit: int = DEFAULT_SUBMIT
    #: How many times the discover cap a zero-auth source is asked for.
    overfetch_factor: float = DEFAULT_OVERFETCH_FACTOR

    def __post_init__(self) -> None:
        values = (self.discover, self.shortlist, self.prepare, self.submit)
        bounds = (
            ("discover", MAX_DISCOVER),
            ("shortlist", MAX_SHORTLIST),
            ("prepare", MAX_PREPARE),
            ("submit", MAX_SUBMIT),
        )
        for (name, maximum), value in zip(bounds, values, strict=True):
            validated = _validated_int(value, f"limits.{name}", minimum=0, maximum=maximum)
            object.__setattr__(self, name, validated)
        object.__setattr__(
            self,
            "overfetch_factor",
            _validated_float(
                self.overfetch_factor,
                "limits.overfetch_factor",
                minimum=MIN_OVERFETCH_FACTOR,
                maximum=MAX_OVERFETCH_FACTOR,
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        """A JSON-safe view of the four budgets and the multiplier."""
        return {
            "discover": self.discover,
            "shortlist": self.shortlist,
            "prepare": self.prepare,
            "submit": self.submit,
            "overfetch_factor": self.overfetch_factor,
        }

    @classmethod
    def from_dict(cls, data: Any) -> SearchLimits:
        """Rebuild from :meth:`to_dict` output; missing keys get defaults."""
        if isinstance(data, SearchLimits):
            return data
        if not isinstance(data, Mapping):
            raise PermanentError(
                "limits must be a mapping of limit names to integers",
                details={"type": type(data).__name__},
            )
        return cls(
            discover=data.get("discover", DEFAULT_DISCOVER),
            shortlist=data.get("shortlist", DEFAULT_SHORTLIST),
            prepare=data.get("prepare", DEFAULT_PREPARE),
            submit=data.get("submit", DEFAULT_SUBMIT),
            overfetch_factor=data.get("overfetch_factor", DEFAULT_OVERFETCH_FACTOR),
        )


@dataclass(frozen=True, slots=True)
class SearchPreferences:
    """The complete, persisted search configuration (spec §56).

    Every field has a default, so a partial configuration is always
    constructible, and :meth:`defaults` is the single place a baseline
    comes from. Nothing here is hard-coded at a call site.
    """

    #: Roles wanted, and roles never wanted. Exclusion is relative to
    #: inclusion, so an empty include list forbids exclusions.
    included_roles: tuple[str, ...] = ()
    excluded_roles: tuple[str, ...] = ()
    #: Canonical role alias -> the label the candidate prefers to see.
    role_aliases: dict[str, str] = field(default_factory=dict)
    #: Locations the candidate will work in, as free-form strings.
    locations: tuple[str, ...] = ()
    #: How far from those locations a posting may be.
    remote_scope: RemoteScope = RemoteScope.UNKNOWN
    employment_types: tuple[EmploymentType, ...] = ()
    seniority_levels: tuple[Seniority, ...] = ()
    #: The work arrangements the candidate accepts: remote, hybrid,
    #: on-site. Empty — the default — accepts every arrangement, so a
    #: configuration that never heard of the option keeps the behaviour it
    #: always had. The vocabulary is the posting's own `RemoteType`, so a
    #: query that says "remote only" maps onto the same words a source used.
    #: `UNKNOWN` is deliberately not accepted: a posting that does not say
    #: where the work happens has not offered an arrangement.
    workplace_types: tuple[RemoteType, ...] = ()
    #: Minimum years of experience required of a posting.
    min_experience_years: int = 0
    #: Salary floors keyed by ``(ISO-4217 currency, SalaryPeriod)``.
    salary_floors: dict[tuple[str, str], int] = field(default_factory=dict)
    #: Skip postings that do not disclose a salary.
    require_disclosed_salary: bool = False
    excluded_companies: CompanyFilter = CompanyFilter()
    preferred_companies: CompanyFilter = CompanyFilter()
    #: Freshness window: postings older than this many days are skipped.
    max_age_days: int = DEFAULT_MAX_AGE_DAYS
    #: The most complex work the candidate wants to be considered for.
    complexity_ceiling: Complexity = Complexity.UNKNOWN
    technologies: tuple[str, ...] = ()
    languages: tuple[str, ...] = ()
    industries: tuple[str, ...] = ()
    #: What a posting's work-authorization sponsorship stance is worth.
    #: `IGNORE` is the default, so a configuration that never heard of
    #: the option keeps exactly the behaviour it always had.
    sponsorship_policy: SponsorshipPolicy = SponsorshipPolicy.IGNORE
    include_worldwide_remote: bool = True
    eligibility_country: str | None = None
    eligibility_policy: EligibilityPolicy = EligibilityPolicy.ALLOW_UNKNOWN_FOR_REVIEW
    limits: SearchLimits = SearchLimits()

    def __post_init__(self) -> None:
        self._normalize_sequences()
        self._normalize_enums()
        self._normalize_nested()
        self._validate_scalars()
        self._validate_roles()
        self._validate_role_aliases()
        self._validate_salary_floors()

    def _normalize_sequences(self) -> None:
        """Coerce every sequence field to a validated tuple."""
        object.__setattr__(
            self, "included_roles", _string_tuple(self.included_roles, "included_roles")
        )
        object.__setattr__(
            self, "excluded_roles", _string_tuple(self.excluded_roles, "excluded_roles")
        )
        object.__setattr__(self, "locations", _string_tuple(self.locations, "locations"))
        object.__setattr__(self, "technologies", _string_tuple(self.technologies, "technologies"))
        object.__setattr__(self, "languages", _string_tuple(self.languages, "languages"))
        object.__setattr__(self, "industries", _string_tuple(self.industries, "industries"))
        object.__setattr__(self, "role_aliases", _string_mapping(self.role_aliases, "role_aliases"))
        object.__setattr__(self, "salary_floors", dict(self.salary_floors))

    def _normalize_enums(self) -> None:
        """Coerce enum fields from members, values or names."""
        object.__setattr__(
            self, "remote_scope", _coerce_member(self.remote_scope, RemoteScope, "remote scope")
        )
        object.__setattr__(
            self,
            "complexity_ceiling",
            _coerce_member(self.complexity_ceiling, Complexity, "complexity ceiling"),
        )
        object.__setattr__(
            self,
            "employment_types",
            tuple(
                _coerce_member(item, EmploymentType, "employment type")
                for item in self.employment_types
            ),
        )
        object.__setattr__(
            self,
            "seniority_levels",
            tuple(
                _coerce_member(item, Seniority, "seniority level") for item in self.seniority_levels
            ),
        )
        object.__setattr__(
            self,
            "workplace_types",
            tuple(
                _coerce_member(item, RemoteType, "workplace type")
                for item in self.workplace_types
                if item not in (None, RemoteType.UNKNOWN, "UNKNOWN")
            ),
        )
        object.__setattr__(
            self,
            "sponsorship_policy",
            _coerce_member(self.sponsorship_policy, SponsorshipPolicy, "sponsorship policy"),
        )

    def _normalize_nested(self) -> None:
        """Coerce nested filters, accepting mappings from persisted state."""
        object.__setattr__(
            self, "excluded_companies", CompanyFilter.from_dict(self.excluded_companies)
        )
        object.__setattr__(
            self, "preferred_companies", CompanyFilter.from_dict(self.preferred_companies)
        )
        object.__setattr__(self, "limits", SearchLimits.from_dict(self.limits))

    def _validate_scalars(self) -> None:
        if self.eligibility_country is not None and self.eligibility_country not in ISO_COUNTRIES:
            raise PermanentError("eligibility_country must be a valid ISO alpha-2 country")
        object.__setattr__(
            self,
            "eligibility_policy",
            _coerce_member(self.eligibility_policy, EligibilityPolicy, "eligibility policy"),
        )
        _validated_int(self.min_experience_years, "min_experience_years", minimum=0)
        _validated_int(self.max_age_days, "max_age_days", minimum=1)
        _validated_bool(self.require_disclosed_salary, "require_disclosed_salary")
        _validated_bool(self.include_worldwide_remote, "include_worldwide_remote")

    def _validate_roles(self) -> None:
        if not self.included_roles and self.excluded_roles:
            raise PermanentError(
                "excluded_roles requires a non-empty included_roles: "
                "exclusion is relative to what is wanted",
                details={"excluded_roles": list(self.excluded_roles)},
            )
        overlap = set(self.included_roles).intersection(self.excluded_roles)
        if overlap:
            raise PermanentError(
                "a role cannot be both included and excluded",
                details={"roles": sorted(overlap)},
            )

    def _validate_role_aliases(self) -> None:
        for alias, label in self.role_aliases.items():
            if not alias.strip() or not label.strip():
                raise PermanentError(
                    "role alias and preferred label must be non-blank strings",
                    details={"alias": alias, "label": label},
                )

    def _validate_salary_floors(self) -> None:
        """Validate each floor and store it under a normalized key."""
        normalized: dict[tuple[str, str], int] = {}
        for raw_key, floor in self.salary_floors.items():
            currency, period = _salary_floor_key(raw_key)
            code = validate_currency(currency)
            cadence = _coerce_member(period, SalaryPeriod, "salary period")
            if cadence is SalaryPeriod.UNKNOWN:
                raise PermanentError(
                    "salary floor period cannot be UNKNOWN",
                    details={"currency": code, "period": str(period)},
                )
            _validated_int(floor, f"salary floor {code}/{cadence.value}", minimum=0)
            normalized[(code, cadence.value)] = floor
        object.__setattr__(self, "salary_floors", normalized)

    @classmethod
    def defaults(cls) -> SearchPreferences:
        """The safe baseline configuration.

        The single place a default configuration comes from: call sites
        start here and override, and never hard-code their own baseline
        (spec §56).
        """
        return cls()

    def to_dict(self) -> dict[str, Any]:
        """A JSON/YAML-serializable view: no datetime, no Decimal, no enums."""
        return {
            "included_roles": list(self.included_roles),
            "excluded_roles": list(self.excluded_roles),
            "role_aliases": dict(self.role_aliases),
            "locations": list(self.locations),
            "remote_scope": self.remote_scope.value,
            "employment_types": [item.value for item in self.employment_types],
            "seniority_levels": [item.value for item in self.seniority_levels],
            "workplace_types": [item.value for item in self.workplace_types],
            "min_experience_years": self.min_experience_years,
            "salary_floors": {
                f"{currency}/{period}": floor
                for (currency, period), floor in self.salary_floors.items()
            },
            "require_disclosed_salary": self.require_disclosed_salary,
            "excluded_companies": self.excluded_companies.to_dict(),
            "preferred_companies": self.preferred_companies.to_dict(),
            "max_age_days": self.max_age_days,
            "complexity_ceiling": self.complexity_ceiling.value,
            "technologies": list(self.technologies),
            "languages": list(self.languages),
            "industries": list(self.industries),
            "sponsorship_policy": self.sponsorship_policy.value,
            "include_worldwide_remote": self.include_worldwide_remote,
            "eligibility_country": self.eligibility_country,
            "eligibility_policy": self.eligibility_policy.value,
            "limits": self.limits.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Any) -> SearchPreferences:
        """Rebuild preferences from :meth:`to_dict` output. Lossless.

        Unknown keys are ignored, so a newer configuration can be read
        by an older build; missing keys fall back to the field defaults.
        """
        if not isinstance(data, Mapping):
            raise PermanentError(
                "search preferences payload must be a mapping",
                details={"type": type(data).__name__},
            )
        return cls(
            included_roles=_string_tuple(data.get("included_roles", ()), "included_roles"),
            excluded_roles=_string_tuple(data.get("excluded_roles", ()), "excluded_roles"),
            role_aliases=_string_mapping(data.get("role_aliases", {}), "role_aliases"),
            locations=_string_tuple(data.get("locations", ()), "locations"),
            remote_scope=_coerce_member(
                data.get("remote_scope", RemoteScope.UNKNOWN.value),
                RemoteScope,
                "remote scope",
            ),
            employment_types=tuple(
                _coerce_member(item, EmploymentType, "employment type")
                for item in _string_tuple(data.get("employment_types", ()), "employment_types")
            ),
            seniority_levels=tuple(
                _coerce_member(item, Seniority, "seniority level")
                for item in _string_tuple(data.get("seniority_levels", ()), "seniority_levels")
            ),
            workplace_types=tuple(
                _coerce_member(item, RemoteType, "workplace type")
                for item in _string_tuple(data.get("workplace_types", ()), "workplace_types")
                if item not in (RemoteType.UNKNOWN, RemoteType.UNKNOWN.value)
            ),
            min_experience_years=data.get("min_experience_years", 0),
            salary_floors=_salary_floors(data.get("salary_floors", {})),
            require_disclosed_salary=data.get("require_disclosed_salary", False),
            excluded_companies=CompanyFilter.from_dict(data.get("excluded_companies", {})),
            preferred_companies=CompanyFilter.from_dict(data.get("preferred_companies", {})),
            max_age_days=data.get("max_age_days", DEFAULT_MAX_AGE_DAYS),
            complexity_ceiling=_coerce_member(
                data.get("complexity_ceiling", Complexity.UNKNOWN.value),
                Complexity,
                "complexity ceiling",
            ),
            technologies=_string_tuple(data.get("technologies", ()), "technologies"),
            languages=_string_tuple(data.get("languages", ()), "languages"),
            industries=_string_tuple(data.get("industries", ()), "industries"),
            sponsorship_policy=_coerce_member(
                data.get("sponsorship_policy", SponsorshipPolicy.IGNORE.value),
                SponsorshipPolicy,
                "sponsorship policy",
            ),
            include_worldwide_remote=data.get("include_worldwide_remote", True),
            eligibility_country=data.get("eligibility_country"),
            eligibility_policy=data.get(
                "eligibility_policy", EligibilityPolicy.ALLOW_UNKNOWN_FOR_REVIEW
            ),
            limits=SearchLimits.from_dict(data.get("limits", {})),
        )

    def to_yaml(self) -> str:
        """Serialize to YAML. Requires pyyaml, which is optional at runtime."""
        import yaml  # type: ignore[import-untyped]

        dumped: Any = yaml.safe_dump(self.to_dict(), sort_keys=False)
        return str(dumped)

    @classmethod
    def from_yaml(cls, text: str) -> SearchPreferences:
        """Rebuild preferences from YAML. Lossless. Requires pyyaml."""
        import yaml

        try:
            data: Any = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise PermanentError(f"invalid search preferences YAML: {exc}") from exc
        return cls.from_dict(data)


def _salary_floors(value: Any) -> dict[tuple[str, str], int]:
    """Parse the serialized ``CURRENCY/PERIOD`` key format back into pairs."""
    if not isinstance(value, Mapping):
        raise PermanentError(
            "salary_floors must be a mapping of 'CURRENCY/PERIOD' keys to integers",
            details={"type": type(value).__name__},
        )
    floors: dict[tuple[str, str], int] = {}
    for key, floor in value.items():
        if not isinstance(key, str) or "/" not in key:
            raise PermanentError(
                f"invalid salary floor key {key!r}: expected 'CURRENCY/PERIOD'",
                details={"key": key},
            )
        currency, _, period = key.partition("/")
        floors[(currency, period)] = floor
    return floors


__all__ = [
    "DEFAULT_DISCOVER",
    "DEFAULT_MAX_AGE_DAYS",
    "DEFAULT_OVERFETCH_FACTOR",
    "DEFAULT_PREPARE",
    "DEFAULT_SHORTLIST",
    "DEFAULT_SUBMIT",
    "MAX_DISCOVER",
    "MAX_OVERFETCH_FACTOR",
    "MAX_PREPARE",
    "MAX_SHORTLIST",
    "MAX_SUBMIT",
    "MIN_OVERFETCH_FACTOR",
    "CompanyFilter",
    "CompanyMatchMode",
    "Complexity",
    "EmploymentType",
    "RemoteScope",
    "SearchLimits",
    "SearchPreferences",
    "SponsorshipPolicy",
]
