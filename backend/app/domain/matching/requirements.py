"""Experience-requirements extraction (spec §7).

`JobRequirements` is the structured form of what a
posting demands: minimum years, leadership and
management, and the required versus preferred
technologies. `parse_requirements` is a deterministic
parser for the phrasings postings actually use — no
model, no guessing:

* ``"5+ years Python required"`` → five required years,
  Python required.
* ``"Kubernetes preferred"`` → Kubernetes preferred.
* ``"3-5 years of experience"`` → a range contributes
  its *floor* as the requirement.
* ``"leadership experience required"`` → leadership
  required.

The rule that matters most (spec §7): **a missing
*preferred* requirement is a gap, never a hard
failure.** `evaluate` enforces it: only required
deficiencies land in `hard_failures`.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from app.domain.common.errors import PermanentError
from app.domain.common.text_norm import KEYWORD_NORMALIZER

#: A year range: "3-5 years", "3 to 5 years". The floor
#: is the requirement; the ceiling is context.
#:
#: The dashes are matched from a table of code points rather
#: than written literally: a dash typed into source is an
#: ambiguous character (RUF001), and the three variants are
#: indistinguishable in most editors.
_DASHES: Final = "".join(chr(code) for code in (0x2010, 0x2011, 0x2012, 0x2013, 0x2014, 0x2015))
_YEAR_RANGE_RE = re.compile(
    rf"\b(\d+)\s*(?:-|[{re.escape(_DASHES)}]|\bto\b)\s*(\d+)\s*years?\b",
    re.IGNORECASE,
)
#: A single year figure: "5 years", "5+ years".
_YEAR_RE = re.compile(r"\b(\d+)\s*\+?\s*years?\b", re.IGNORECASE)

#: Phrasings that make a clause a requirement. A clause
#: with no polarity word is a requirement: a posting
#: lists what it wants.
_REQUIRED_SIGNALS: tuple[str, ...] = (
    "required",
    "must have",
    "must be",
    "necessary",
    "needed",
)
#: Phrasings that soften a clause into a preference.
_PREFERRED_SIGNALS: tuple[str, ...] = (
    "preferred",
    "nice to have",
    "nice-to-have",
    "is a plus",
    "a plus",
    "advantage",
)
_LEADERSHIP_SIGNALS: tuple[str, ...] = ("leadership",)
_MANAGEMENT_SIGNALS: tuple[str, ...] = (
    "management",
    "managing",
    "people management",
)

#: Words that frame a requirement but are not
#: technologies themselves. Standard stopwords are
#: already removed by `KEYWORD_NORMALIZER`; this list
#: covers the domain vocabulary ("experience",
#: "development", "management", ...) that would
#: otherwise leak into the technology sets and veto
#: every candidate.
_REQUIREMENT_FILLER: frozenset[str] = frozenset(
    {
        # experience / years vocabulary
        "experience",
        "experiences",
        "exp",
        "year",
        "years",
        "yr",
        "yrs",
        "or",
        "more",
        "at",
        "least",
        "minimum",
        "min",
        "maximum",
        "max",
        "up",
        "to",
        "of",
        "with",
        "and",
        "the",
        "a",
        "an",
        "in",
        "on",
        # polarity vocabulary
        "required",
        "require",
        "requires",
        "preferred",
        "prefer",
        "prefers",
        "must",
        "have",
        "has",
        "had",
        "necessary",
        "needed",
        "need",
        "plus",
        "advantage",
        "nice",
        # leadership / management vocabulary
        "leadership",
        "management",
        "manager",
        "managing",
        "manage",
        "team",
        "teams",
        "people",
        "person",
        # evaluation vocabulary
        "knowledge",
        "familiar",
        "expertise",
        "strong",
        "solid",
        "hands",
        "proven",
        "track",
        "record",
        "background",
        "level",
        "senior",
        "junior",
        "proficient",
        "proficiency",
        "excellent",
        "deep",
        "practical",
        "real",
        "world",
        "industry",
        "career",
        # role / activity vocabulary: a role or an
        # activity is not a technology
        "development",
        "developer",
        "developers",
        "engineering",
        "engineer",
        "engineers",
        "skills",
        "skill",
        "environment",
        "work",
        "working",
        "worked",
        "using",
        "use",
        "used",
    }
)

#: Abbreviations whose periods must not split clauses.
_ABBREVIATIONS: tuple[str, ...] = ("e.g.", "i.e.", "etc.", "vs.", "approx.")


@dataclass(frozen=True, slots=True)
class JobRequirements:
    """What a posting demands, structured (spec §7).

    ``required_years`` and ``preferred_years`` are
    minimums. ``required_tech`` and ``preferred_tech``
    are normalized (lowercased, deduplicated, sorted)
    technology tokens, so comparison is exact and
    deterministic.
    """

    required_years: int = 0
    preferred_years: int = 0
    leadership_required: bool = False
    management_required: bool = False
    required_tech: tuple[str, ...] = ()
    preferred_tech: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in ("required_years", "preferred_years"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise PermanentError(
                    f"{name} must be a non-negative integer, got {value!r}",
                    details={"field": name, "value": value},
                )
        object.__setattr__(self, "required_tech", _normalized_tech(self.required_tech))
        object.__setattr__(self, "preferred_tech", _normalized_tech(self.preferred_tech))

    def evaluate(
        self,
        *,
        years: int = 0,
        technologies: Sequence[str] = (),
        leadership: bool = False,
        management: bool = False,
    ) -> RequirementsEvaluation:
        """Check a candidate profile against these requirements.

        The candidate profile is expressed explicitly —
        years of experience, technologies, and whether
        leadership or management experience is present —
        because deriving it from career facts is the
        caller's job (the scoring cascade does it from
        the retrieved facts).
        """
        candidate_tech = _technology_keys(technologies)
        return RequirementsEvaluation(
            missing_required_tech=tuple(
                tech for tech in self.required_tech if tech not in candidate_tech
            ),
            missing_preferred_tech=tuple(
                tech for tech in self.preferred_tech if tech not in candidate_tech
            ),
            years_shortfall=max(self.required_years - years, 0),
            leadership_missing=self.leadership_required and not leadership,
            management_missing=self.management_required and not management,
        )

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe serialization."""
        return {
            "required_years": self.required_years,
            "preferred_years": self.preferred_years,
            "leadership_required": self.leadership_required,
            "management_required": self.management_required,
            "required_tech": list(self.required_tech),
            "preferred_tech": list(self.preferred_tech),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> JobRequirements:
        """Rebuild from :meth:`to_dict` output. Lossless."""
        if not isinstance(data, Mapping):
            raise PermanentError(
                "a JobRequirements payload must be a mapping",
                details={"type": type(data).__name__},
            )
        return cls(
            required_years=int(data.get("required_years", 0)),
            preferred_years=int(data.get("preferred_years", 0)),
            leadership_required=bool(data.get("leadership_required", False)),
            management_required=bool(data.get("management_required", False)),
            required_tech=tuple(str(t) for t in data.get("required_tech") or ()),
            preferred_tech=tuple(str(t) for t in data.get("preferred_tech") or ()),
        )


@dataclass(frozen=True, slots=True)
class RequirementsEvaluation:
    """The result of checking a candidate against requirements."""

    missing_required_tech: tuple[str, ...] = ()
    missing_preferred_tech: tuple[str, ...] = ()
    years_shortfall: int = 0
    leadership_missing: bool = False
    management_missing: bool = False

    @property
    def hard_failures(self) -> tuple[str, ...]:
        """Required deficiencies only.

        A missing *preferred* requirement is a gap, never
        a hard failure (spec §7): preferences describe
        the ideal candidate, and treating one as a veto
        would filter out every good match.
        """
        failures: list[str] = []
        if self.years_shortfall > 0:
            failures.append(f"years of experience shortfall: {self.years_shortfall} year(s) short")
        failures.extend(
            f"missing required technology: {tech}" for tech in self.missing_required_tech
        )
        if self.leadership_missing:
            failures.append("leadership experience required")
        if self.management_missing:
            failures.append("management experience required")
        return tuple(failures)

    @property
    def gaps(self) -> tuple[str, ...]:
        """Preferred deficiencies: soft, never vetoing."""
        return tuple(
            f"missing preferred technology: {tech}" for tech in self.missing_preferred_tech
        )


def parse_requirements(text: str) -> JobRequirements:
    """Parse requirement phrasings into `JobRequirements`.

    Deterministic: the same text always yields the same
    value object. Clauses are merged — the highest
    required year floor wins, and technology sets are
    unions — so a multi-line requirements block parses
    into one coherent requirement set.
    """
    required_years = 0
    preferred_years = 0
    leadership = False
    management = False
    required_tech: set[str] = set()
    preferred_tech: set[str] = set()

    for clause in _clauses(text):
        preferred = _is_preferred(clause)
        years = _years_in(clause)
        if preferred:
            preferred_years = max(preferred_years, years)
        else:
            required_years = max(required_years, years)
        if not preferred:
            leadership = leadership or _has_signal(clause, _LEADERSHIP_SIGNALS)
            management = management or _has_signal(clause, _MANAGEMENT_SIGNALS)
        tech = _technology_tokens(clause)
        if preferred:
            preferred_tech.update(tech)
        else:
            required_tech.update(tech)

    return JobRequirements(
        required_years=required_years,
        preferred_years=preferred_years,
        leadership_required=leadership,
        management_required=management,
        required_tech=tuple(sorted(required_tech)),
        preferred_tech=tuple(sorted(preferred_tech)),
    )


# ---------------------------------------------------------------------------
# Parser internals
# ---------------------------------------------------------------------------


def _clauses(text: str) -> list[str]:
    """Split requirement text into individual clauses.

    Splits on newlines, semicolons, bullet markers and
    sentence boundaries. Abbreviations such as ``e.g.``
    are protected first so their periods do not split a
    clause in the middle.
    """
    protected = text
    for placeholder, abbreviation in enumerate(_ABBREVIATIONS):
        protected = protected.replace(abbreviation, f" {placeholder}\x00 ")
    parts = re.split(r"[\n;•]|(?<=\.)\s+|\s+[-*]\s+", protected)
    restored = (part.replace("\x00", ".").strip(" -•*.,:") for part in parts)
    return [part for part in restored if part]


def _is_preferred(clause: str) -> bool:
    """Whether a clause states a preference.

    A clause that says both (``"X required, Y preferred"``)
    is a requirement: required wins, because under-
    filtering is the safer failure.
    """
    lowered = clause.casefold()
    if any(signal in lowered for signal in _REQUIRED_SIGNALS):
        return False
    return any(signal in lowered for signal in _PREFERRED_SIGNALS)


def _years_in(clause: str) -> int:
    """The year floor a clause states, or 0.

    A range contributes its floor: "3-5 years" demands
    at least three.
    """
    range_match = _YEAR_RANGE_RE.search(clause)
    if range_match is not None:
        return int(range_match.group(1))
    single = _YEAR_RE.search(clause)
    if single is not None:
        return int(single.group(1))
    return 0


def _has_signal(clause: str, signals: tuple[str, ...]) -> bool:
    lowered = clause.casefold()
    return any(signal in lowered for signal in signals)


def _technology_tokens(clause: str) -> tuple[str, ...]:
    """The technology tokens a clause names.

    Year figures, polarity words, leadership/management
    vocabulary and framing filler are removed first; the
    remaining normalized tokens are the technologies.
    """
    cleaned = _YEAR_RANGE_RE.sub(" ", clause)
    cleaned = _YEAR_RE.sub(" ", cleaned)
    tokens = KEYWORD_NORMALIZER.tokens(cleaned)
    return tuple(token for token in tokens if token not in _REQUIREMENT_FILLER)


def _normalized_tech(tech: Sequence[str]) -> tuple[str, ...]:
    """Normalize a technology list: lowercase, sorted, deduplicated."""
    return tuple(sorted({str(item).strip().casefold() for item in tech if str(item).strip()}))


def _technology_keys(technologies: Sequence[str]) -> frozenset[str]:
    """The normalized token set of a candidate's technologies.

    Tokenized exactly like requirement text, so "CI/CD"
    on either side compares equal to "ci cd".
    """
    keys: set[str] = set()
    for technology in technologies:
        keys.update(KEYWORD_NORMALIZER.tokens(technology))
    return frozenset(keys)


__all__ = [
    "JobRequirements",
    "RequirementsEvaluation",
    "parse_requirements",
]
