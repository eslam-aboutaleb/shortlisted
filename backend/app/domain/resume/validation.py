"""Claim-level truthfulness validation (master plan §2.4.7).

Every numeric claim in a tailored CV - a number, a
percentage, an amount of money, a duration, a year -
must appear in the source text. The check is
deterministic on purpose: numeric tokens are extracted
with one regex and compared as multisets, so the same
pair of texts always yields the same verdict. An
emphasised bullet whose numbers changed is blocked
here, before anything is persisted.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Final

#: A numeric claim: a run of digits with optional thousand
#: separators, an optional decimal part and an optional
#: percent sign. "5", "1,000", "2.5" and "20%" are claims;
#: the unit around them ("years", "users", "USD") is not,
#: because a unit can be reworded but a number cannot.
_CLAIM_RE: Final[re.Pattern[str]] = re.compile(r"\d+(?:[.,]\d+)*%?")


@dataclass(frozen=True, slots=True)
class ClaimViolation:
    """One numeric claim the source text does not back."""

    claim: str
    source_claims: tuple[str, ...]

    @property
    def message(self) -> str:
        return f"numeric claim {self.claim!r} is not present in the source"


@dataclass(frozen=True, slots=True)
class ClaimReport:
    """The verdict of comparing two texts' numeric claims."""

    valid: bool
    violations: tuple[ClaimViolation, ...] = ()
    source_claims: tuple[str, ...] = ()
    tailored_claims: tuple[str, ...] = ()

    @property
    def violation_count(self) -> int:
        return len(self.violations)

    def as_dict(self) -> dict[str, object]:
        """The report as a JSON-safe dict, for the version row."""
        return {
            "valid": self.valid,
            "violations": [
                {
                    "claim": violation.claim,
                    "source_claims": list(violation.source_claims),
                }
                for violation in self.violations
            ],
            "source_claims": list(self.source_claims),
            "tailored_claims": list(self.tailored_claims),
        }


def numeric_claims(text: str) -> tuple[str, ...]:
    """The numeric claims of a text, in order of appearance."""
    return tuple(_CLAIM_RE.findall(text or ""))


def validate_claims(source_text: str, tailored_text: str) -> ClaimReport:
    """Compare the tailored text's claims against the source's.

    Every claim of the tailored text must be matched by a
    claim of the source text, one for one: a multiset
    comparison, so a number may be reused only as often as
    the source uses it. A claim the source lacks - or has
    already spent - is a violation. Dropping a claim is
    always allowed; inventing one never is.
    """
    source = numeric_claims(source_text)
    tailored = numeric_claims(tailored_text)
    available = Counter(source)
    violations: list[ClaimViolation] = []
    for claim in tailored:
        if available[claim] > 0:
            available[claim] -= 1
        else:
            violations.append(ClaimViolation(claim=claim, source_claims=tuple(sorted(set(source)))))
    return ClaimReport(
        valid=not violations,
        violations=tuple(violations),
        source_claims=tuple(source),
        tailored_claims=tuple(tailored),
    )


__all__ = [
    "ClaimReport",
    "ClaimViolation",
    "numeric_claims",
    "validate_claims",
]
