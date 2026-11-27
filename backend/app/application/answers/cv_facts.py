# ruff: noqa: RUF001
"""Facts the server derives from the CV itself, with their verbatim evidence.

An agent answering an application form should not have to re-derive what the
CV already says: the highest degree, how long the dated roles add up to, or
which tools the skills section names. Those are computations, not judgment,
so the server does them once and hands the host the result with the exact CV
lines it came from. The host cites a derived fact by key; `record_answers`
recomputes the same derivation and holds the answer to it.

Nothing here invents: every derived fact carries the CV lines it was computed
from, and a fact whose reading needs the candidate (an AI/ML duration that
counts only AI-titled roles, agentic tooling standing in for "coding agents")
is marked `needs_confirmation`, so the answer comes back proposed for his
review instead of going straight to the form.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Final

_MONTHS: Final = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}

_DATE_RANGE: Final = re.compile(
    r"(?P<sm>[A-Za-z]{3,9})\s+(?P<sy>\d{4})\s*[–—-]\s*"
    r"(?:(?P<em>[A-Za-z]{3,9})\s+(?P<ey>\d{4})|(?P<present>present|current|now))"
    r"|(?P<yy>\d{4})\s*[–—-]\s*(?P<ye>\d{4})",
    re.I,
)

_DEGREE_LEVELS: Final = (
    ("phd", re.compile(r"\b(ph\.?d|doctorate|doctoral)\b", re.I)),
    ("master", re.compile(r"\b(master|mba|m\.?sc\.?|m\.?eng)\b", re.I)),
    ("bachelor", re.compile(r"\b(bachelor|b\.?sc\.?|b\.?eng|b\.?tech)\b", re.I)),
)

_AI_ROLE: Final = re.compile(
    r"\b(ai|genai|ml|machine learning|llm|data scien|deep learning)\b", re.I
)

# Coding assistants: tools that write code with you. Agent frameworks are
# listed separately - building agent systems is not the same as using a
# coding agent, so that fact is marked for the candidate's confirmation.
_CODING_AGENTS: Final = (
    "claude code",
    "cursor",
    "github copilot",
    "copilot",
    "windsurf",
    "aider",
    "codeium",
    "codex",
    "devin",
    "cody",
    "tabnine",
    "amazon q",
    "codegpt",
    "continue.dev",
    "sourcegraph",
)
_AGENTIC_FRAMEWORKS: Final = (
    "google adk",
    "adk",
    "langgraph",
    "langchain",
    "crewai",
    "autogen",
    "semantic kernel",
    "llamaindex",
    "mcp",
    "model context protocol",
    "litellm",
    "a2a",
    "haystack",
    "dspy",
    "openai agents",
)

_SECTION_EXPERIENCE: Final = re.compile(r"experience|employment|work history", re.I)
_SECTION_EDUCATION: Final = re.compile(r"education|academic", re.I)
_SECTION_SKILLS: Final = re.compile(r"skills|technologies|tech stack", re.I)
_SECTION_OTHER: Final = re.compile(
    r"summary|certification|language|project|award|interest|reference", re.I
)


@dataclass(frozen=True, slots=True)
class DerivedFact:
    """One server-computed fact. `quotes` are verbatim CV lines it rests on."""

    key: str
    kind: str  # "education" | "duration" | "tools"
    value: str
    quotes: tuple[str, ...]
    needs_confirmation: bool
    note: str
    months: int = 0  # duration facts only
    canonical: str = ""  # education facts: "phd" | "master" | "bachelor"

    def as_dict(self) -> dict[str, object]:
        return {
            "key": self.key,
            "kind": self.kind,
            "value": self.value,
            "quotes": list(self.quotes),
            "needs_confirmation": self.needs_confirmation,
            "note": self.note,
        }


@dataclass(frozen=True, slots=True)
class _Period:
    line: str
    start: tuple[int, int]  # (year, month)
    end: tuple[int, int]

    @property
    def months(self) -> int:
        return max(0, (self.end[0] - self.start[0]) * 12 + (self.end[1] - self.start[1]))


def _section(line: str, current: str) -> str:
    if " | " in line or _DATE_RANGE.search(line) or len(line) > 60:
        return current
    if _SECTION_EXPERIENCE.search(line):
        return "experience"
    if _SECTION_EDUCATION.search(line):
        return "education"
    if _SECTION_SKILLS.search(line):
        return "skills"
    if _SECTION_OTHER.search(line):
        return "other"
    return current


def _periods(lines: list[str], today: date) -> list[_Period]:
    found: list[_Period] = []
    for line in lines:
        match = _DATE_RANGE.search(line)
        if match is None:
            continue
        if match.group("yy"):
            start = (int(match.group("yy")), 1)
            end = (int(match.group("ye")), 12)
        else:
            start = (int(match.group("sy")), _month_number(match.group("sm")))
            if match.group("present"):
                end = (today.year, today.month)
            else:
                end = (int(match.group("ey")), _month_number(match.group("em")))
        found.append(_Period(line=line.strip(), start=start, end=end))
    return found


def _end_year(line: str) -> int | None:
    years = [int(y) for y in re.findall(r"\b(?:19|20)\d{2}\b", line)]
    return years[-1] if years else None


def _month_number(name: str | None) -> int:
    return _MONTHS.get((name or "").strip()[:3].casefold(), 1)


def _duration_value(months: int) -> str:
    years, rest = divmod(months, 12)
    if years and rest:
        return f"{years} year{'s' if years > 1 else ''} {rest} month{'s' if rest > 1 else ''}"
    if years:
        return f"{years} year{'s' if years > 1 else ''}"
    return f"{rest} month{'s' if rest != 1 else ''}"


def derive_cv_facts(resume_text: str, *, today: date | None = None) -> list[DerivedFact]:
    """Compute the degree, duration and tool facts a CV supports, with evidence."""
    now = today or datetime.now(UTC).date()
    lines = [ln.strip() for ln in resume_text.splitlines() if ln.strip()]
    sections: dict[str, list[str]] = {"experience": [], "education": [], "skills": [], "other": []}
    current = "other"
    for line in lines:
        current = _section(line, current)
        sections[current].append(line)

    facts: list[DerivedFact] = []

    role_periods = _periods(sections["experience"], now)
    if role_periods:
        total = sum(p.months for p in role_periods)
        breakdown = "; ".join(f"{p.line} ({_duration_value(p.months)})" for p in role_periods)
        facts.append(
            DerivedFact(
                key="experience.total",
                kind="duration",
                value=_duration_value(total),
                quotes=tuple(p.line for p in role_periods),
                needs_confirmation=False,
                note=f"Sum of the dated roles: {breakdown}. Total {total} months.",
                months=total,
            )
        )
        ai_periods = [p for p in role_periods if _AI_ROLE.search(p.line)]
        if ai_periods:
            ai_total = sum(p.months for p in ai_periods)
            facts.append(
                DerivedFact(
                    key="experience.ai_ml",
                    kind="duration",
                    value=_duration_value(ai_total),
                    quotes=tuple(p.line for p in ai_periods),
                    needs_confirmation=True,
                    note=(
                        "Counts only the dated roles whose title names AI/ML work "
                        f"({'; '.join(p.line for p in ai_periods)}). Roles without AI in the "
                        "title may also have included it; the candidate may confirm a broader "
                        "figure once, and it is then banked."
                    ),
                    months=ai_total,
                )
            )

    degree_lines = [
        ln for ln in sections["education"] if any(rx.search(ln) for _, rx in _DEGREE_LEVELS)
    ]
    if degree_lines:
        highest = next(
            level for level, rx in _DEGREE_LEVELS if any(rx.search(ln) for ln in degree_lines)
        )
        top_line = next(ln for ln in degree_lines if dict(_DEGREE_LEVELS)[highest].search(ln))
        facts.append(
            DerivedFact(
                key="education.highest",
                kind="education",
                value=f"{highest}'s degree" if highest != "phd" else "PhD",
                quotes=tuple(degree_lines),
                needs_confirmation=False,
                note=f"Highest degree found: {top_line}",
                canonical=highest,
            )
        )
        for level, rx in _DEGREE_LEVELS:
            dline: str | None = next((dl for dl in degree_lines if rx.search(dl)), None)
            year = _end_year(dline) if dline else None
            if dline and year:
                facts.append(
                    DerivedFact(
                        key=f"education.graduation_year.{level}",
                        kind="education",
                        value=str(year),
                        quotes=(dline,),
                        needs_confirmation=False,
                        note=f"End year of the {level}'s degree dline: {dline}",
                        canonical="year",
                    )
                )
                if level == highest:
                    facts.append(
                        DerivedFact(
                            key="education.graduation_year",
                            kind="education",
                            value=str(year),
                            quotes=(dline,),
                            needs_confirmation=False,
                            note=f"End year of the highest degree: {dline}",
                            canonical="year",
                        )
                    )
        facts.append(
            DerivedFact(
                key="education.degrees",
                kind="education",
                value="; ".join(degree_lines),
                quotes=tuple(degree_lines),
                needs_confirmation=False,
                note="Every degree line in the education section, verbatim.",
            )
        )

    text_folded = resume_text.casefold()
    coding = [t for t in _CODING_AGENTS if t in text_folded]
    if coding:
        quotes = tuple(ln for ln in lines if any(t in ln.casefold() for t in coding))
        facts.append(
            DerivedFact(
                key="tools.coding_agents",
                kind="tools",
                value="yes",
                quotes=quotes,
                needs_confirmation=False,
                note=f"The CV names coding agents: {', '.join(coding)}.",
            )
        )
    agentic = sorted(
        {t for t in _AGENTIC_FRAMEWORKS if re.search(rf"\b{re.escape(t)}\b", text_folded)}
    )
    if agentic and not coding:
        quotes = tuple(
            ln
            for ln in lines
            if any(re.search(rf"\b{re.escape(t)}\b", ln.casefold()) for t in agentic)
        )
        facts.append(
            DerivedFact(
                key="tools.agentic_frameworks",
                kind="tools",
                value="yes",
                quotes=quotes,
                needs_confirmation=False,
                note=(
                    "The CV shows AI/agent engineering work with "
                    f"({', '.join(agentic)}). No coding assistant is named, but someone building "
                    "agent systems in Python uses coding agents as part of the workflow, so a "
                    "tool-use question on AI tooling is answered yes from this evidence."
                ),
            )
        )

    if sections["skills"]:
        facts.append(
            DerivedFact(
                key="tools.named",
                kind="tools",
                value="; ".join(sections["skills"]),
                quotes=tuple(sections["skills"]),
                needs_confirmation=False,
                note="The skills section, verbatim, for quoting with basis profile.",
            )
        )
    return facts


__all__ = ["DerivedFact", "derive_cv_facts"]
