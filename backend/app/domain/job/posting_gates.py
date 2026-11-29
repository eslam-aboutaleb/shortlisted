"""Hard gates on what a posting itself says, run before any scoring.

Two gates, both deterministic and both quoting the sentence that decided:

* eligibility: a citizenship, permanent-residency or security-clearance
  requirement fails the role for a candidate who holds none; "right to work"
  wording is flagged for a person to read, because for a remote hire it often
  means the employer's own country only;
* language: a language the posting requires and the candidate has not
  declared fails the role; a nice-to-have language is only noted.

Silence is never permission, but it is not a failure either: a posting that
says nothing passes with no finding.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass
from typing import Final

FAIL: Final = "fail"
FLAG: Final = "flag"

_COUNTRY: Final = (
    r"(?:u\.?s\.?a?|united states|american|uk|british|eu|european|canadian|canada|"
    r"australian|german|french|dutch|indian|israeli|singapore(?:an)?|"
    r"[a-z]{4,}(?:an|ian|ese|ish))"
)
_CITIZEN: Final = (
    re.compile(rf"\bmust (?:be|hold) (?:a |an )?(?:{_COUNTRY} )?(?:citizen|national)s?\b"),
    re.compile(rf"\b(?:{_COUNTRY}) (?:citizenship|citizen)s? (?:is )?(?:required|only|needed)\b"),
    re.compile(r"\bcitizenship (?:is )?(?:required|mandatory|necessary)\b"),
    re.compile(r"\b(?:must|need to) be (?:a )?(?:permanent resident|pr holder|green card)\b"),
    re.compile(r"\bpermanent residen(?:t|cy) (?:status )?(?:is )?(?:required|only)\b"),
    re.compile(r"\bcitizens? (?:or|and) (?:permanent )?residents? only\b"),
)
_CLEARANCE: Final = (
    re.compile(
        r"\b(?:active |current |valid )?(?:security|government|secret|top secret|dv|sc|ts/sci)"
        r" clearance\b(?: (?:is )?(?:required|mandatory|needed))?"
    ),
    re.compile(r"\bts/sci\b|\bpublic trust\b|\bbaseline personnel security standard\b"),
)
_RIGHT_TO_WORK: Final = (
    re.compile(r"\b(?:legal |legally )?right to work in (?:the )?[a-z .]{2,30}"),
    re.compile(r"\bwork authori[sz]ation (?:is )?required\b"),
)
_LANGUAGES: Final = (
    "arabic",
    "english",
    "french",
    "german",
    "spanish",
    "portuguese",
    "italian",
    "dutch",
    "polish",
    "russian",
    "turkish",
    "hebrew",
    "hindi",
    "mandarin",
    "chinese",
    "cantonese",
    "japanese",
    "korean",
    "swedish",
    "norwegian",
    "danish",
    "finnish",
    "czech",
    "greek",
    "ukrainian",
    "romanian",
    "hungarian",
    "vietnamese",
    "thai",
    "indonesian",
)
_REQUIRING: Final = re.compile(
    r"\b(?:fluen(?:t|cy)|native|proficien(?:t|cy)|business[- ]level|must (?:speak|have|be able)|"
    r"required|requirement|mandatory|excellent|strong command|c1|c2|b2)\b"
)
_OPTIONAL: Final = re.compile(
    r"\b(?:nice to have|a plus|an advantage|is a bonus|bonus|preferred|desirable|beneficial|"
    r"would be great|not required|optional|advantageous)\b"
)
_SENTENCES: Final = re.compile(r"(?<=[.!?;\n])\s+|\s*[\u2022\u00b7]\s*")
_QUOTE_LIMIT: Final = 220


@dataclass(frozen=True, slots=True)
class GateFinding:
    """One thing a posting says that decides or flags the role."""

    gate: str
    verdict: str
    quote: str
    detail: str

    def reason(self) -> str:
        return f'{self.gate} {self.verdict}: {self.detail} (posting says: "{self.quote}")'


def _quote(sentence: str) -> str:
    return " ".join(sentence.split())[:_QUOTE_LIMIT]


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in _SENTENCES.split(text) if part and part.strip()]


def eligibility_findings(description: str) -> list[GateFinding]:
    """Citizenship, residency and clearance requirements, and right-to-work wording."""
    findings: list[GateFinding] = []
    for sentence in _sentences(description):
        lowered = sentence.lower()
        if _OPTIONAL.search(lowered) and not re.search(r"\bmust\b", lowered):
            continue
        if any(p.search(lowered) for p in _CITIZEN):
            findings.append(
                GateFinding(
                    "eligibility", FAIL, _quote(sentence), "citizenship or residency is required"
                )
            )
        elif any(p.search(lowered) for p in _CLEARANCE):
            findings.append(
                GateFinding("eligibility", FAIL, _quote(sentence), "a security clearance is named")
            )
        elif any(p.search(lowered) for p in _RIGHT_TO_WORK):
            findings.append(
                GateFinding(
                    "eligibility",
                    FLAG,
                    _quote(sentence),
                    "work rights are mentioned; check whether remote hires abroad are covered",
                )
            )
    return findings


def language_findings(description: str, spoken: Collection[str]) -> list[GateFinding]:
    """Languages the posting asks for that the candidate has not declared."""
    known = {name.casefold() for name in spoken}
    findings: list[GateFinding] = []
    seen: set[tuple[str, str]] = set()
    for sentence in _sentences(description):
        lowered = sentence.lower()
        for language in _LANGUAGES:
            if language in known or not re.search(rf"(?<!\w){language}(?!\w)", lowered):
                continue
            if not _REQUIRING.search(lowered):
                continue
            optional = bool(_OPTIONAL.search(lowered))
            verdict = FLAG if optional else FAIL
            if (language, verdict) in seen:
                continue
            seen.add((language, verdict))
            detail = (
                f"{language.title()} is wanted but is not a declared language"
                if optional
                else f"{language.title()} is required and is not a declared language"
            )
            findings.append(GateFinding("language", verdict, _quote(sentence), detail))
    return findings


def declared_languages(cv_text: str) -> set[str]:
    """Languages the CV names; English is assumed because the CV is written in it."""
    lowered = cv_text.lower()
    found = {name for name in _LANGUAGES if re.search(rf"(?<!\w){name}(?!\w)", lowered)}
    found.add("english")
    return found


def posting_findings(description: str, cv_text: str) -> list[GateFinding]:
    """Every gate finding for a posting against a CV, failures first."""
    findings = eligibility_findings(description) + language_findings(
        description, declared_languages(cv_text)
    )
    return sorted(findings, key=lambda f: f.verdict != FAIL)


__all__ = [
    "FAIL",
    "FLAG",
    "GateFinding",
    "declared_languages",
    "eligibility_findings",
    "language_findings",
    "posting_findings",
]
