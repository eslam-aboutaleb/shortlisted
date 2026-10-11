"""Validation for the canonical candidate profile.

The profile dataclasses are records, not validators (Plan 30):
they accept what they are given so a half-filled profile can
exist during onboarding. This module is the gate that reports
what is missing or inconsistent. Three rules:

* **Required fields are errors.** A profile without a name, an
  email or a single experience entry cannot back an application,
  so `is_valid` is `False` and the caller decides what to do.
* **Inconsistencies are warnings, not errors.** An in-progress
  education without an expected completion date is a gap a
  reviewer can fill, not a reason to refuse the profile.
* **Completeness is a score, not a verdict.** It is the weighted
  fraction of the schema the candidate filled in, so the UI can
  show progress and the pipeline can rank profiles by how much
  they can support.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from app.domain.candidate.profile import CandidateProfile

#: CEFR bands, the only level codes accepted besides plain English.
_CEFR_RE: Final[re.Pattern[str]] = re.compile(r"^[ABC][1-2]$", re.IGNORECASE)

#: Plain-English level words, case-folded before comparison.
_PLAIN_LEVELS: Final[frozenset[str]] = frozenset(
    {
        "native",
        "fluent",
        "professional",
        "working",
        "basic",
        "elementary",
        "beginner",
        "intermediate",
        "advanced",
        "expert",
    }
)

#: Section checks behind the completeness score. Weights sum to
#: 1.0 so the score is a fraction of the whole schema; identity
#: and experience weigh most because applications cannot exist
#: without them.
_COMPLETENESS_CHECKS: Final[tuple[tuple[str, float, Callable[[CandidateProfile], bool]], ...]] = (
    ("identity.name", 0.10, lambda p: bool(p.identity.name.strip())),
    ("identity.email", 0.10, lambda p: bool(p.identity.email.strip())),
    ("identity.phone", 0.05, lambda p: bool(p.identity.phone.strip())),
    ("identity.location", 0.05, lambda p: bool(p.identity.location.strip())),
    (
        "identity.linkedin_url",
        0.025,
        lambda p: bool(p.identity.linkedin_url.strip()),
    ),
    (
        "identity.github_url",
        0.025,
        lambda p: bool(p.identity.github_url.strip()),
    ),
    ("languages", 0.05, lambda p: bool(p.languages)),
    ("education", 0.075, lambda p: bool(p.education)),
    ("experience", 0.15, lambda p: bool(p.experience)),
    ("projects", 0.075, lambda p: bool(p.projects)),
    (
        "technical_skills.programming_ml",
        0.05,
        lambda p: bool(p.technical_skills.programming_ml),
    ),
    (
        "technical_skills.domain_expertise",
        0.025,
        lambda p: bool(p.technical_skills.domain_expertise),
    ),
    (
        "technical_skills.software_tools",
        0.025,
        lambda p: bool(p.technical_skills.software_tools),
    ),
    ("publications", 0.05, lambda p: bool(p.publications)),
    ("awards", 0.05, lambda p: bool(p.awards)),
    ("references", 0.05, lambda p: bool(p.references)),
    (
        "behavioral_profile_id",
        0.025,
        lambda p: p.behavioral_profile_id is not None,
    ),
    (
        "writing_style_id",
        0.025,
        lambda p: p.writing_style_id is not None,
    ),
)


@dataclass(frozen=True, slots=True)
class ValidationResult:
    """The verdict of validating one canonical profile."""

    is_valid: bool
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    completeness: float = 0.0

    @property
    def error_count(self) -> int:
        return len(self.errors)

    @property
    def warning_count(self) -> int:
        return len(self.warnings)

    def as_dict(self) -> dict[str, object]:
        """The report as a JSON-safe dict, for API responses."""
        return {
            "is_valid": self.is_valid,
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "completeness": self.completeness,
        }


def _is_known_level(level: str) -> bool:
    """Whether a language level is a CEFR band or plain English."""
    folded = level.strip().casefold()
    return bool(_CEFR_RE.match(folded)) or folded in _PLAIN_LEVELS


def validate_profile(profile: CandidateProfile) -> ValidationResult:
    """Validate one canonical candidate profile.

    Required fields (identity name, identity email, at least one
    experience entry) produce errors and make the profile invalid.
    Inconsistencies (an in-progress education without an expected
    completion, a language level that is neither CEFR nor plain
    English) produce warnings. `completeness` is the weighted
    fraction of the schema that is filled in, in [0, 1].
    """
    errors: list[str] = []
    warnings: list[str] = []

    if not profile.identity.name.strip():
        errors.append("identity.name is required")
    if not profile.identity.email.strip():
        errors.append("identity.email is required")
    elif "@" not in profile.identity.email:
        errors.append("identity.email must contain '@'")
    if not profile.experience:
        errors.append("at least one experience entry is required")

    for index, education in enumerate(profile.education):
        if education.in_progress and not (education.expected_completion or "").strip():
            warnings.append(
                f"education[{index}] is in progress but has no expected_completion",
            )

    for index, language in enumerate(profile.languages):
        level = language.level.strip()
        if level and not _is_known_level(level):
            warnings.append(
                f"languages[{index}] level {level!r} is neither a CEFR band "
                "(A1-C2) nor plain English",
            )

    completeness = sum(weight for _, weight, check in _COMPLETENESS_CHECKS if check(profile))
    return ValidationResult(
        is_valid=not errors,
        errors=tuple(errors),
        warnings=tuple(warnings),
        completeness=round(float(completeness), 4),
    )


__all__ = [
    "ValidationResult",
    "validate_profile",
]
