# ruff: noqa: RUF001
"""Server-side CV derivation: degrees, durations and named tools."""

from __future__ import annotations

from datetime import date

import pytest

from app.application.answers.cv_facts import derive_cv_facts

pytestmark = pytest.mark.unit

_TODAY = date(2026, 11, 27)

CV = """Eslam Ehab Aboutaleb
Senior AI Fullstack / GenAI Engineer
Professional Experience
Senior AI / Fullstack Engineer | VALEO AI4ALL Mar 2025 – Present
Designed multi-agent AI systems using Google ADK and LangGraph.
Software Application Engineer | VALEO VCORE Aug 2021 – Mar 2025
Engineered Python and Groovy automation tools.
Software Test Engineer | Singleclic Nov 2020 – Aug 2021
Designed automation frameworks using Selenium.
Technical Skills
AI Agents & Orchestration: Google ADK, LangGraph, LangChain, A2A Protocol, MCP, LiteLLM
Backend: FastAPI, Flask, REST APIs
Education
Master of Business Administration (AI in Business Track) | AAST | 2023 – 2025
B.Sc. Mechatronics Engineering | October 6 University | 2015 – 2019
"""


def _by_key(text: str) -> dict[str, object]:
    return {f.key: f for f in derive_cv_facts(text, today=_TODAY)}


class TestDurations:
    def test_total_sums_the_dated_roles(self) -> None:
        fact = _by_key(CV)["experience.total"]
        assert fact.months == 9 + 43 + 20  # type: ignore[attr-defined]
        assert fact.value == "6 years"  # type: ignore[attr-defined]
        assert fact.needs_confirmation is False  # type: ignore[attr-defined]
        assert len(fact.quotes) == 3  # type: ignore[attr-defined]
        assert all(q in CV for q in fact.quotes)  # type: ignore[attr-defined]

    def test_ai_ml_counts_only_ai_titled_roles_and_needs_confirmation(self) -> None:
        fact = _by_key(CV)["experience.ai_ml"]
        assert fact.months == 20  # type: ignore[attr-defined]
        assert fact.value == "1 year 8 months"  # type: ignore[attr-defined]
        assert fact.needs_confirmation is True  # type: ignore[attr-defined]
        assert fact.quotes == ("Senior AI / Fullstack Engineer | VALEO AI4ALL Mar 2025 – Present",)  # type: ignore[attr-defined]

    def test_no_dated_roles_means_no_duration_facts(self) -> None:
        assert "experience.total" not in _by_key("A CV with no dates at all.")


class TestEducation:
    def test_highest_degree_with_verbatim_quotes(self) -> None:
        fact = _by_key(CV)["education.highest"]
        assert fact.value == "master's degree"  # type: ignore[attr-defined]
        assert fact.canonical == "master"  # type: ignore[attr-defined]
        assert fact.needs_confirmation is False  # type: ignore[attr-defined]
        assert any("Master of Business Administration" in q for q in fact.quotes)  # type: ignore[attr-defined]

    def test_phd_outranks_master(self) -> None:
        text = CV + "\nPhD Computer Science | MIT | 2026 – 2028\n"
        assert _by_key(text)["education.highest"].value == "PhD"  # type: ignore[attr-defined]


class TestTools:
    def test_agentic_frameworks_answer_tool_questions(self) -> None:
        fact = _by_key(CV)["tools.agentic_frameworks"]
        assert fact.value == "yes"  # type: ignore[attr-defined]
        assert fact.needs_confirmation is False  # type: ignore[attr-defined]
        assert "tools.coding_agents" not in _by_key(CV)

    def test_named_coding_assistant_is_direct(self) -> None:
        text = CV + "\nDaily driver: Claude Code and Cursor for all Python work.\n"
        facts = _by_key(text)
        assert facts["tools.coding_agents"].needs_confirmation is False  # type: ignore[attr-defined]
        assert "tools.agentic_frameworks" not in facts

    def test_skills_section_is_listed_verbatim(self) -> None:
        fact = _by_key(CV)["tools.named"]
        assert all(q in CV for q in fact.quotes)  # type: ignore[attr-defined]
