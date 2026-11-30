from __future__ import annotations

import pytest

from app.application.matching.profile_relevance import (
    MAX_TECHNOLOGIES,
    query_from_profile,
    query_from_resume_text,
)
from app.domain.candidate.profile import CandidateProfile, ExperienceEntry, TechnicalSkills

pytestmark = pytest.mark.unit


def ml_profile() -> CandidateProfile:
    return CandidateProfile(
        experience=(
            ExperienceEntry(title="Machine Learning Engineer", company="Acme"),
            ExperienceEntry(title="AI Engineer", company="Beta"),
            ExperienceEntry(title="Retail Assistant", company="Gamma"),
        ),
        technical_skills=TechnicalSkills(
            programming_ml=("python", "pytorch", "scikit-learn"),
            domain_expertise=("nlp", "computer vision"),
            software_tools=("docker", "jira", "git"),
        ),
    )


def test_a_cv_profile_names_the_roles_it_shows() -> None:
    relevance = query_from_profile(ml_profile())
    assert {"ml", "ai"} <= relevance.title_words
    assert "data" in relevance.families


def test_the_roles_a_cv_shows_bring_in_their_neighbouring_titles() -> None:
    relevance = query_from_profile(ml_profile())
    for title in (
        "ML Engineer",
        "Machine Learning Engineer",
        "AI Full Stack Engineer",
        "Forward Deployed Engineer",
        "Applied Scientist",
    ):
        assert relevance.accepts(title=title), title
    assert not relevance.accepts(title="Account Executive")
    assert not relevance.accepts(title="QA Engineer")


def test_a_title_the_families_do_not_know_is_not_turned_into_a_keyword() -> None:
    relevance = query_from_profile(
        CandidateProfile(experience=(ExperienceEntry(title="Retail Assistant"),))
    )
    assert relevance.empty()


def test_only_skills_the_search_can_expand_are_used() -> None:
    profile = CandidateProfile(
        technical_skills=TechnicalSkills(
            programming_ml=("jira", "excel", "python"),
            software_tools=("sap",),
        )
    )
    relevance = query_from_profile(profile)
    assert "python" in relevance.demand_words
    assert "jira" not in relevance.demand_words
    assert "sap" not in relevance.demand_words


def test_a_long_skill_list_is_capped() -> None:
    skills = tuple(f"python{index}" for index in range(30))
    profile = CandidateProfile(
        technical_skills=TechnicalSkills(programming_ml=("python", *skills, "docker"))
    )
    relevance = query_from_profile(profile)
    assert "python" in relevance.demand_words
    assert len(relevance.demand_words) < MAX_TECHNOLOGIES + 20


def test_an_empty_profile_states_nothing() -> None:
    assert query_from_profile(CandidateProfile()).empty()


CV_TEXT = """Eslam Aboutaleb
Senior AI Fullstack / GenAI Engineer
Professional Summary
Senior AI/Fullstack engineer working on production GenAI applications and RAG systems.
Professional Experience
Senior AI / Fullstack Engineer | Acme AI Mar 2025 - Present
Built multi-agent systems with LangGraph and Python, deploying on GCP with Terraform and Docker.
Machine Learning Engineer | Beta Jan 2023 - Feb 2025
Trained models with PyTorch and served them behind FastAPI.
Skills
Python, PyTorch, Docker, PostgreSQL, React, Jira
"""


def test_a_cv_text_names_the_roles_it_shows() -> None:
    relevance = query_from_resume_text(CV_TEXT)
    assert {"ai", "genai", "ml"} <= relevance.title_words
    assert "data" in relevance.families


def test_a_cv_text_brings_in_the_neighbouring_titles() -> None:
    relevance = query_from_resume_text(CV_TEXT)
    for title in ("ML Engineer", "GenAI Engineer", "Forward Deployed Engineer"):
        assert relevance.accepts(title=title), title
    assert not relevance.accepts(title="Account Executive")
    assert not relevance.accepts(title="QA Engineer")


def test_only_the_technologies_the_search_knows_are_read_from_the_text() -> None:
    relevance = query_from_resume_text(CV_TEXT)
    assert "python" in relevance.demand_words
    assert "pytorch" in relevance.demand_words
    assert "jira" not in relevance.demand_words


def test_a_text_with_no_role_line_states_nothing() -> None:
    assert query_from_resume_text("Waiting for the right opportunity.").empty()
