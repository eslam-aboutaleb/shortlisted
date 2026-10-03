"""Rule-based CV section detection.

The first heading of a CV block is the strongest signal for
what the block contains. This module maps that heading onto
a fixed set of sections with a confidence, so the extraction
agent can weight a block by its section instead of treating
the whole CV as undifferentiated text.

The rule layer is deliberately conservative: a heading it
does not recognise yields `UNKNOWN` with low confidence, and
the caller decides whether to ask the LLM. A wrong section
label is worse than an unknown one, because it routes a
block's facts into the wrong part of the profile.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from app.domain.common.text_norm import DEFAULT_NORMALIZER


class SectionLabel(StrEnum):
    """The sections a CV block can belong to."""

    CONTACT = "contact"
    SUMMARY = "summary"
    EXPERIENCE = "experience"
    PROJECTS = "projects"
    EDUCATION = "education"
    SKILLS = "skills"
    CERTIFICATIONS = "certifications"
    LANGUAGES = "languages"
    UNKNOWN = "unknown"


#: Heading variants per section. Keys are the normalised
#: (case-folded, punctuation-stripped) heading text.
_SECTION_HEADINGS: Final[dict[SectionLabel, frozenset[str]]] = {
    SectionLabel.CONTACT: frozenset({"contact", "contact information", "contact details"}),
    SectionLabel.SUMMARY: frozenset(
        {
            "summary",
            "professional summary",
            "about",
            "profile",
            "career summary",
            "career profile",
        }
    ),
    SectionLabel.EXPERIENCE: frozenset(
        {
            "experience",
            "work experience",
            "employment history",
            "professional experience",
            "career history",
            "work history",
            "employment",
        }
    ),
    SectionLabel.PROJECTS: frozenset(
        {"projects", "project experience", "selected projects", "portfolio"}
    ),
    SectionLabel.EDUCATION: frozenset(
        {"education", "educational background", "academic background"}
    ),
    SectionLabel.SKILLS: frozenset(
        {
            "skills",
            "technical skills",
            "competencies",
            "core competencies",
            "key skills",
            "expertise",
        }
    ),
    SectionLabel.CERTIFICATIONS: frozenset(
        {
            "certifications",
            "certificates",
            "licenses",
            "certifications and licenses",
        }
    ),
    SectionLabel.LANGUAGES: frozenset({"languages", "language skills"}),
}

#: Reverse map: normalised heading -> section.
_HEADING_TO_SECTION: Final[dict[str, SectionLabel]] = {
    heading: section for section, headings in _SECTION_HEADINGS.items() for heading in headings
}

#: A heading is usually a short line. Longer first lines are
#: prose, not headings, and must not be matched.
_MAX_HEADING_WORDS: Final[int] = 6

_HEADING_SPLIT_RE = re.compile(r"[\n:]+")


@dataclass(frozen=True, slots=True)
class SectionResult:
    """The section a block was classified into, and how sure."""

    label: SectionLabel
    confidence: float
    heading: str | None = None


class SectionClassifier:
    """Classifies CV blocks by their heading.

    Stateless and deterministic. Confidence is 1.0 for an
    exact heading match and degrades for partial matches, so
    a caller can threshold on it.
    """

    def classify_heading(self, heading: str) -> SectionResult:
        """Classify a single heading string."""
        cleaned = (heading or "").strip()
        if not cleaned:
            return SectionResult(label=SectionLabel.UNKNOWN, confidence=0.0, heading=None)
        normalized = DEFAULT_NORMALIZER.normalize(cleaned)
        words = normalized.split()
        if len(words) > _MAX_HEADING_WORDS:
            # Prose, not a heading.
            return SectionResult(
                label=SectionLabel.UNKNOWN,
                confidence=0.0,
                heading=cleaned,
            )
        exact = _HEADING_TO_SECTION.get(normalized)
        if exact is not None:
            return SectionResult(label=exact, confidence=1.0, heading=cleaned)
        # Partial match: a heading that *contains* a known
        # heading ("senior experience" contains "experience")
        # is a weaker signal.
        for known, section in _HEADING_TO_SECTION.items():
            if known in normalized:
                return SectionResult(label=section, confidence=0.6, heading=cleaned)
        return SectionResult(label=SectionLabel.UNKNOWN, confidence=0.0, heading=cleaned)

    def classify_block(self, block: str) -> SectionResult:
        """Classify a CV block by its first line.

        The first line of a block is its heading in the common
        layouts. A block with no heading is `UNKNOWN`.
        """
        text = (block or "").strip()
        if not text:
            return SectionResult(label=SectionLabel.UNKNOWN, confidence=0.0, heading=None)
        first_line = _HEADING_SPLIT_RE.split(text, maxsplit=1)[0].strip()
        return self.classify_heading(first_line)


def classify_blocks(blocks: list[str]) -> list[SectionResult]:
    """Classify every block, preserving order."""
    classifier = SectionClassifier()
    return [classifier.classify_block(block) for block in blocks]


__all__ = [
    "SectionClassifier",
    "SectionLabel",
    "SectionResult",
    "classify_blocks",
]
