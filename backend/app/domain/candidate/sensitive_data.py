"""Sensitive-data scan (spec §20, sub-plan 2.2.6).

The extraction schema forbids demographic *keys*, so a
model cannot populate a ``race`` field. But a
prompt-injected CV can hide a demographic attribute in
*prose* - a summary that reads "30-year-old female
developer" carries the attribute in free text, not in
a field. This scanner is the post-extraction assertion
that no such attribute was produced or stored.

It is a safety net, not a parser: a finding is flagged
for review, never silently dropped, because a false
positive (a "black box" test on a CV) is a cheaper
mistake than a false negative (a demographic attribute
reaching an employer).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum


class DemographicCategory(StrEnum):
    """The attribute classes spec §20 forbids storing."""

    GENDER = "gender"
    AGE = "age"
    RACE = "race"
    RELIGION = "religion"
    NATIONALITY = "nationality"
    DISABILITY = "disability"
    MARITAL_STATUS = "marital_status"
    SEXUAL_ORIENTATION = "sexual_orientation"
    VETERAN_STATUS = "veteran_status"
    PREGNANCY = "pregnancy"


@dataclass(frozen=True, slots=True)
class SensitiveFinding:
    """One demographic attribute found in text."""

    category: DemographicCategory
    matched_text: str
    start: int
    end: int


#: Each pattern is anchored to word boundaries so that
#: "manager" is not "man" and "shepherd" is not "she".
#: Experience ("5 years of experience") is deliberately
#: not an age pattern: only "years old", "yo" and a
#: birth year count.
_PATTERNS: tuple[tuple[DemographicCategory, re.Pattern[str]], ...] = (
    (
        DemographicCategory.GENDER,
        re.compile(r"\b(male|female|m/f|f/m)\b", re.I),
    ),
    (
        DemographicCategory.GENDER,
        re.compile(r"\b(mr|mrs|ms|miss)\.", re.I),
    ),
    (
        DemographicCategory.AGE,
        re.compile(r"\bage\s*:?\s*\d{1,3}\b", re.I),
    ),
    (
        DemographicCategory.AGE,
        re.compile(r"\b\d{1,3}\s*(?:years?\s*old|yo\b|y\.o\.)", re.I),
    ),
    (
        DemographicCategory.AGE,
        re.compile(r"\bborn\s+(?:in\s*)?\d{4}\b", re.I),
    ),
    (
        DemographicCategory.RACE,
        re.compile(
            r"\b(african[\s-]?american|black|hispanic|latino|latina|"
            r"asian|caucasian|middle[\s-]?eastern|native[\s-]?american|"
            r"pacific[\s-]?islander|white)\b",
            re.I,
        ),
    ),
    (
        DemographicCategory.RELIGION,
        re.compile(
            r"\b(christian|christianity|muslim|islam|jewish|judaism|"
            r"hindu|hinduism|buddhist|buddhism|catholic|protestant|"
            r"sikh|sikhism|atheist|atheism|agnostic|shinto|taoist|jain)\b",
            re.I,
        ),
    ),
    (
        DemographicCategory.NATIONALITY,
        re.compile(
            r"\b(egyptian|american|canadian|british|german|indian|"
            r"pakistani|chinese|japanese|korean|brazilian|mexican|"
            r"nigerian|kenyan|south[\s-]?african|australian|italian|"
            r"dutch|swedish|norwegian|danish|finnish|polish|russian|"
            r"turkish|arab|emirati|saudi)\b",
            re.I,
        ),
    ),
    (
        DemographicCategory.DISABILITY,
        re.compile(
            r"\b(disabled|disability|blind|deaf|wheelchair|paraplegic|"
            r"quadriplegic|autistic|down[\s-]?syndrome)\b",
            re.I,
        ),
    ),
    (
        DemographicCategory.MARITAL_STATUS,
        re.compile(r"\b(married|divorced|widowed|marital\s+status)\b", re.I),
    ),
    (
        DemographicCategory.SEXUAL_ORIENTATION,
        re.compile(
            r"\b(heterosexual|homosexual|bisexual|lgbtq?|queer|"
            r"sexual\s+orientation)\b",
            re.I,
        ),
    ),
    (
        DemographicCategory.VETERAN_STATUS,
        re.compile(r"\b(veteran|veteran\s+status|military\s+service)\b", re.I),
    ),
    (
        DemographicCategory.PREGNANCY,
        re.compile(r"\b(pregnant|pregnancy)\b", re.I),
    ),
)


class SensitiveDataScan:
    """Scans extracted text for demographic attributes.

    Pure and stateless: the same text always yields the
    same findings, in document order.
    """

    def scan(self, text: str) -> list[SensitiveFinding]:
        """Return every demographic attribute found, in
        the order it appears in the text.

        Overlapping matches are resolved in favour of the
        longest span, so "African American" is reported
        once as a race, not again as a nationality.
        """
        if not text:
            return []
        matches: list[tuple[int, int, DemographicCategory, str]] = []
        for category, pattern in _PATTERNS:
            for match in pattern.finditer(text):
                matches.append((match.start(), match.end(), category, match.group()))
        # Longest span first at each start position, so a
        # compound term wins over a term it contains.
        matches.sort(key=lambda m: (m[0], -(m[1] - m[0])))
        findings: list[SensitiveFinding] = []
        last_end = -1
        for start, end, category, matched in matches:
            if start < last_end:
                continue
            findings.append(
                SensitiveFinding(
                    category=category,
                    matched_text=matched,
                    start=start,
                    end=end,
                )
            )
            last_end = end
        findings.sort(key=lambda finding: (finding.start, finding.end))
        return findings

    def is_clean(self, text: str) -> bool:
        """True when no demographic attribute is present."""
        return not self.scan(text)

    def scan_all(self, texts: Sequence[str]) -> list[SensitiveFinding]:
        """Scan several texts, keeping document order."""
        findings: list[SensitiveFinding] = []
        for text in texts:
            findings.extend(self.scan(text))
        return findings


__all__ = [
    "DemographicCategory",
    "SensitiveDataScan",
    "SensitiveFinding",
]
