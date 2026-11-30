from __future__ import annotations

import pytest

from app.application.matching.role_relevance import QueryRelevance

pytestmark = pytest.mark.unit


def python_query() -> QueryRelevance:
    return QueryRelevance.build(technologies=("python",))


def typescript_query() -> QueryRelevance:
    return QueryRelevance.build(technologies=("typescript",))


@pytest.mark.parametrize(
    "title",
    [
        "Backend Engineer",
        "Senior Backend Developer",
        "Full Stack Engineer",
        "Full-Stack Software Engineer",
        "Automation Engineer",
        "AI Engineer",
        "Data Engineer",
        "Machine Learning Engineer",
        "Software Engineer, Python",
        "Python Developer",
    ],
)
def test_a_python_search_brings_back_the_roles_python_is_hired_for(title: str) -> None:
    assert python_query().accepts(title=title)


@pytest.mark.parametrize(
    "title",
    ["Backend Engineer", "Frontend Engineer", "Full Stack Developer", "Node Developer"],
)
def test_a_typescript_search_brings_back_its_role_families(title: str) -> None:
    assert typescript_query().accepts(title=title)


@pytest.mark.parametrize(
    "title",
    ["QA Engineer", "Software Engineer Intern", "Solutions Engineer", "Sales Engineer"],
)
def test_roles_the_candidate_did_not_ask_for_stay_out(title: str) -> None:
    assert not python_query().accepts(title=title, requirement_words=("python",))


def test_a_plain_engineering_title_counts_when_the_requirements_name_the_technology() -> None:
    assert python_query().accepts(
        title="Software Engineer",
        requirement_words=("python", "fastapi", "postgres"),
    )


def test_a_plain_engineering_title_without_the_technology_does_not_count() -> None:
    assert not python_query().accepts(
        title="Software Engineer",
        requirement_words=("java", "spring"),
    )


def test_another_family_stays_out_even_when_the_requirements_name_the_technology() -> None:
    assert not python_query().accepts(
        title="Site Reliability Engineer",
        requirement_words=("python", "terraform"),
    )


def test_a_stated_role_matches_its_own_words_without_a_technology() -> None:
    relevance = QueryRelevance.build(roles=("backend engineer",))
    assert relevance.accepts(title="Backend Developer")
    assert not relevance.accepts(title="Product Designer")


def test_free_text_narrows_by_its_own_words() -> None:
    relevance = QueryRelevance.build(query="remote python automation")
    assert relevance.accepts(title="Automation Engineer")
    assert not relevance.accepts(title="Account Executive")


def test_nothing_stated_filters_nothing() -> None:
    relevance = QueryRelevance.build()
    assert relevance.empty()
    assert relevance.accepts(title="Warehouse Operative")


def test_an_unknown_technology_still_matches_its_own_title_word() -> None:
    relevance = QueryRelevance.build(technologies=("elixir",))
    assert relevance.accepts(title="Elixir Developer")
    assert not relevance.accepts(title="Frontend Engineer", requirement_words=("react",))


def test_the_word_engineer_in_the_requested_role_is_not_itself_a_match() -> None:
    relevance = QueryRelevance.build(roles=("backend engineer",), technologies=("python",))
    assert not relevance.accepts(
        title="Staff Site Reliability Engineer",
        requirement_words=("backend", "engineer", "python"),
    )
    assert relevance.accepts(
        title="Senior Backend Software Engineer",
        requirement_words=("backend", "engineer", "python"),
    )


def ai_engineer_query() -> QueryRelevance:
    return QueryRelevance.build(roles=("ai engineer",))


@pytest.mark.parametrize(
    "title",
    [
        "ML Engineer",
        "Machine Learning Engineer",
        "AI Full Stack Engineer",
        "Forward Deployed Engineer",
        "LLM Engineer",
        "GenAI Engineer",
        "NLP Engineer",
        "Applied Scientist",
        "Computer Vision Engineer",
    ],
)
def test_an_ai_engineer_search_brings_back_its_neighbouring_titles(title: str) -> None:
    assert ai_engineer_query().accepts(title=title)


@pytest.mark.parametrize(
    "title",
    ["Backend Engineer", "QA Engineer", "Sales Engineer", "Account Executive"],
)
def test_a_neighbouring_role_does_not_become_any_role(title: str) -> None:
    assert not ai_engineer_query().accepts(title=title, requirement_words=("python",))


def test_a_plain_title_counts_for_a_stated_role_when_the_requirements_name_its_practice() -> None:
    assert ai_engineer_query().accepts(
        title="Software Engineer", requirement_words=("pytorch", "llm")
    )
    assert not ai_engineer_query().accepts(
        title="Software Engineer", requirement_words=("java", "spring")
    )


def test_every_stated_role_expands_the_same_way() -> None:
    devops = QueryRelevance.build(roles=("devops engineer",))
    assert devops.accepts(title="Site Reliability Engineer")
    assert devops.accepts(title="Platform Engineer")
    assert not devops.accepts(title="Frontend Engineer")

    frontend = QueryRelevance.build(roles=("frontend engineer",))
    assert frontend.accepts(title="React Developer")
    assert not frontend.accepts(title="Backend Engineer")


def test_a_role_the_families_do_not_know_keeps_its_own_wording_only() -> None:
    relevance = QueryRelevance.build(roles=("technical writer",))
    assert relevance.accepts(title="Senior Technical Writer")
    assert not relevance.accepts(title="Software Engineer", requirement_words=("python",))


def test_the_search_phrase_prefers_the_stated_roles() -> None:
    relevance = QueryRelevance.build(roles=("ai engineer",), technologies=("python",))
    assert relevance.phrase == "ai engineer python"
    assert QueryRelevance.build(query="remote ml roles").phrase == "remote ml roles"
    assert QueryRelevance.build().phrase == ""


def test_the_primary_families_come_from_the_roles_not_the_skills() -> None:
    from_cv = QueryRelevance.build(
        roles=("ai engineer",), technologies=("terraform", "docker", "python")
    )
    assert from_cv.primary_families == frozenset({"data"})
    assert "devops" in from_cv.families
    assert "devops" not in from_cv.primary_families


def test_a_role_the_families_know_now_includes_the_newer_families() -> None:
    qa = QueryRelevance.build(roles=("qa engineer",))
    assert qa.accepts(title="QA Automation Engineer")
    assert qa.accepts(title="SDET")
    assert not qa.accepts(title="Backend Engineer")

    ios = QueryRelevance.build(roles=("ios engineer",))
    assert ios.accepts(title="Android Developer")
    assert ios.accepts(title="React Native Developer")

    security = QueryRelevance.build(roles=("security engineer",))
    assert security.accepts(title="Application Security Engineer")

    product = QueryRelevance.build(roles=("product manager",))
    assert product.accepts(title="Senior Product Manager")


def test_a_qa_title_is_still_off_target_when_qa_was_not_asked_for() -> None:
    assert not QueryRelevance.build(technologies=("python",)).accepts(
        title="QA Engineer", requirement_words=("python",)
    )
    assert not QueryRelevance.build(roles=("backend engineer",)).accepts(
        title="Software Engineer Intern", requirement_words=("backend",)
    )


def cv_query() -> QueryRelevance:
    """What a CV that says AI and data produces, with the skills beside it."""
    return QueryRelevance.build(
        roles=("ai engineer", "machine learning engineer", "data scientist"),
        technologies=("python", "pytorch"),
    )


@pytest.mark.parametrize(
    "title",
    [
        "Staff Compensation Analyst",
        "Staff Marketing Data Scientist",
        "Group Product Manager, Data Platforms",
        "Marketing Analytics Manager",
        "Compensation Manager",
        "Financial Analyst, Data Team",
        "Sales Data Analyst",
    ],
)
def test_a_title_in_another_department_does_not_pass_on_one_data_word(title: str) -> None:
    """A data word in the title is not a data role: the head noun's qualifiers decide."""
    assert not cv_query().accepts(title=title, requirement_words=("python", "pytorch", "ml"))


@pytest.mark.parametrize(
    "title",
    [
        "Data Scientist",
        "Senior Data Analyst",
        "Machine Learning Engineer II",
        "Data Scientist, Marketing",
        "Data Engineer - Payments",
        "Computer Vision Engineer",
        "Software Engineer - AI Tooling",
        "Applied Scientist, Recommendations",
    ],
)
def test_the_candidates_own_roles_and_their_neighbours_still_pass(title: str) -> None:
    assert cv_query().accepts(title=title)


def test_a_role_the_candidate_asked_for_keeps_its_own_qualifier() -> None:
    """The rule follows what was asked for, not a list of forbidden departments."""
    marketing = QueryRelevance.build(roles=("marketing data scientist",))
    assert marketing.accepts(title="Staff Marketing Data Scientist")
    assert not marketing.accepts(title="Staff Compensation Analyst")


def test_a_bare_role_head_noun_does_not_make_a_department_role_a_data_role() -> None:
    data = QueryRelevance.build(roles=("data scientist",))
    assert not data.accepts(
        title="Financial Analyst", requirement_words=("sql", "python", "dashboards")
    )
    assert data.accepts(title="Data Analyst", requirement_words=("sql",))


def test_a_bare_role_word_does_not_carry_another_department_into_a_data_search() -> None:
    """The second half of the title is a description; "Manager" is not a request."""
    assert not cv_query().accepts(
        title="Manager, Business Risk and AI Automation",
        requirement_words=("ai", "quality", "stakeholders", "test"),
    )
    assert cv_query().accepts(title="Machine Learning Manager")
