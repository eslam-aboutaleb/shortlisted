from __future__ import annotations

import pytest

from app.application.matching.profile_relevance import MAX_TECHNOLOGIES, query_from_profile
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
