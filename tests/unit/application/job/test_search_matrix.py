"""Search matrix expansion (spec §66).

The matrix is the cross-product of the candidate's
roles, their aliases and their locations, expanded
into one `JobQuery` per cell. It is data — returned
to the caller, persisted to `search_matrix_entries`,
and inspectable in the UI — never a hidden
implementation detail. A user-edited alias always
wins over a built-in one.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.application.job.search_matrix import (
    DEFAULT_ROLE_ALIASES,
    ROLE_FAMILIES,
    SearchMatrix,
    SearchMatrixEntry,
    expand,
)
from app.domain.job_search.preferences import (
    DEFAULT_PREPARE,
    CompanyFilter,
    RemoteScope,
    SearchLimits,
    SearchPreferences,
)

pytestmark = pytest.mark.unit


def _prefs(**overrides: object) -> SearchPreferences:
    fields: dict[str, object] = {"included_roles": ("AI Engineer",)}
    fields.update(overrides)
    return SearchPreferences(**fields)  # type: ignore[arg-type]


def test_the_role_itself_is_always_a_term() -> None:
    matrix = expand(_prefs())
    assert len(matrix.entries) == 1
    assert matrix.entries[0].alias == "AI Engineer"
    assert matrix.entries[0].label == "AI Engineer"


def test_freshness_cutoff_is_carried_to_each_source_query() -> None:
    cutoff = datetime(2026, 10, 1, tzinfo=UTC)

    matrix = expand(
        _prefs(included_roles=("AI fullstack engineer",), locations=("Egypt",)),
        since=cutoff,
    )

    assert len(matrix.entries) == 1
    assert matrix.entries[0].query.keywords == ("AI fullstack engineer",)
    assert matrix.entries[0].query.location == "Egypt"
    assert matrix.entries[0].query.since == cutoff


def test_default_aliases_expand_the_matrix() -> None:
    matrix = expand(_prefs(included_roles=("Software Engineer",)))
    aliases = [entry.alias for entry in matrix.entries]
    assert aliases == [
        "Software Engineer",
        *DEFAULT_ROLE_ALIASES["software engineer"],
    ]


def test_a_user_alias_labeling_the_role_expands_the_matrix() -> None:
    prefs = _prefs(role_aliases={"ai eng": "AI Engineer"})
    matrix = expand(prefs)
    aliases = [entry.alias for entry in matrix.entries]
    assert aliases == ["AI Engineer", "ai eng"]


def test_a_user_override_of_an_alias_wins() -> None:
    prefs = _prefs(
        included_roles=("Software Engineer",),
        role_aliases={"swe": "Software Developer"},
    )
    matrix = expand(prefs)
    by_alias = {entry.alias: entry for entry in matrix.entries}
    assert by_alias["swe"].label == "Software Developer"
    assert by_alias["Software Engineer"].label == "Software Engineer"


def test_a_user_alias_for_another_role_is_not_added() -> None:
    prefs = _prefs(role_aliases={"swe": "Software Engineer"})
    matrix = expand(prefs)
    aliases = [entry.alias for entry in matrix.entries]
    assert aliases == ["AI Engineer"]


def test_the_role_family_is_detected_from_the_role_tokens() -> None:
    cases = {
        "AI Engineer": "data",
        "Backend Engineer": "backend",
        "Frontend Developer": "frontend",
        "DevOps Engineer": "devops",
        "Marketing Manager": "general",
    }
    for role, family in cases.items():
        matrix = expand(_prefs(included_roles=(role,)))
        assert matrix.entries[0].role_family == family, role


def test_every_role_family_has_keywords() -> None:
    assert set(ROLE_FAMILIES) >= {"backend", "frontend", "data", "devops"}
    assert all(keywords for keywords in ROLE_FAMILIES.values())


def test_the_seniority_is_detected_from_the_role_title() -> None:
    senior = expand(_prefs(included_roles=("Senior AI Engineer",)))
    plain = expand(_prefs(included_roles=("AI Engineer",)))
    assert senior.entries[0].seniority == "SENIOR"
    assert plain.entries[0].seniority == "UNKNOWN"


def test_each_location_produces_its_own_query() -> None:
    prefs = _prefs(locations=("Cairo", "Berlin"))
    matrix = expand(prefs)
    assert len(matrix.entries) == 2
    assert [entry.query.location for entry in matrix.entries] == [
        "Cairo",
        "Berlin",
    ]
    assert all(entry.locations == ("Cairo", "Berlin") for entry in matrix.entries)


def test_a_role_with_no_locations_searches_everywhere() -> None:
    matrix = expand(_prefs())
    assert matrix.entries[0].query.location is None


def test_remote_only_is_true_only_for_a_remote_scoped_preference() -> None:
    """`remote_only` asks the source for remote work, so it is set only
    when the candidate actually asked for remote work.

    `SITE_ONLY` is the opposite preference: sending it as
    `remote_only=True` asks every source for remote postings and then
    filters them all out.
    """
    for scope in (RemoteScope.GLOBAL, RemoteScope.COUNTRY, RemoteScope.REGION):
        matrix = expand(_prefs(remote_scope=scope))
        assert all(entry.remote_only for entry in matrix.entries), scope
        assert all(entry.query.remote_only for entry in matrix.entries), scope
    for scope in (RemoteScope.SITE_ONLY, RemoteScope.UNKNOWN):
        matrix = expand(_prefs(remote_scope=scope))
        assert not any(entry.remote_only for entry in matrix.entries), scope
        assert not any(entry.query.remote_only for entry in matrix.entries), scope


def test_queries_carry_the_preference_scope() -> None:
    prefs = _prefs(
        locations=("Cairo",),
        remote_scope=RemoteScope.COUNTRY,
    )
    matrix = expand(prefs)
    query = matrix.entries[0].query
    assert query.roles == ("AI Engineer",)
    assert query.locations == ("Cairo",)
    assert query.remote_scope is RemoteScope.COUNTRY
    assert query.keywords == ("AI Engineer",)


def test_salary_floors_are_annualized_per_currency() -> None:
    prefs = _prefs(salary_floors={("EGP", "MONTH"): 25000, ("USD", "YEAR"): 100000})
    matrix = expand(prefs)
    entry = matrix.entries[0]
    assert entry.min_salary_egp_annual == 300000
    assert entry.min_salary_usd_annual == 100000
    assert entry.currency_floor_mode == "MAX"


def test_a_floor_in_an_unknown_currency_is_ignored() -> None:
    prefs = _prefs(salary_floors={("JPY", "YEAR"): 1000000})
    matrix = expand(prefs)
    entry = matrix.entries[0]
    assert entry.min_salary_egp_annual is None
    assert entry.min_salary_usd_annual is None


def test_the_matrix_carries_excluded_companies_and_max_applications() -> None:
    prefs = _prefs(
        excluded_companies=CompanyFilter(names=("Acme",)),
        limits=SearchLimits(prepare=8),
    )
    matrix = expand(prefs)
    entry = matrix.entries[0]
    assert entry.excluded_companies == ("Acme",)
    assert entry.max_applications == 8
    assert entry.is_active is True


def test_the_matrix_is_inspectable_as_data() -> None:
    prefs = _prefs(
        locations=("Cairo",),
        salary_floors={("EGP", "MONTH"): 25000},
    )
    matrix = expand(prefs)
    data = matrix.to_dicts()
    assert len(data) == 1
    assert data[0]["role_family"] == "data"
    assert data[0]["seniority"] == "UNKNOWN"
    assert data[0]["locations"] == ["Cairo"]
    assert data[0]["remote_only"] is False
    assert data[0]["keywords"] == ["AI Engineer"]
    assert data[0]["excluded_companies"] == []
    assert data[0]["min_salary_egp_annual"] == 300000
    assert data[0]["min_salary_usd_annual"] is None
    assert data[0]["currency_floor_mode"] == "MAX"
    assert data[0]["is_active"] is True
    assert data[0]["max_applications"] == DEFAULT_PREPARE


def test_the_matrix_exposes_its_queries() -> None:
    prefs = _prefs(included_roles=("AI Engineer",), locations=("Cairo",))
    matrix = expand(prefs)
    assert matrix.queries == tuple(entry.query for entry in matrix.entries)


def test_no_included_roles_yields_an_empty_matrix() -> None:
    matrix = expand(_prefs(included_roles=()))
    assert matrix == SearchMatrix(())
    assert matrix.queries == ()
    assert matrix.to_dicts() == ()


def test_entries_are_search_matrix_entries() -> None:
    matrix = expand(_prefs())
    assert all(isinstance(entry, SearchMatrixEntry) for entry in matrix.entries)


def test_a_multi_role_preference_expands_every_role() -> None:
    prefs = _prefs(
        included_roles=("AI Engineer", "Backend Engineer"),
        locations=("Cairo",),
    )
    matrix = expand(prefs)
    roles = [entry.role for entry in matrix.entries]
    assert roles == ["AI Engineer", "Backend Engineer", "Backend Engineer"]
    aliases = [entry.alias for entry in matrix.entries]
    assert aliases == [
        "AI Engineer",
        "Backend Engineer",
        "backend developer",
    ]
    assert len(matrix.entries) == 3


def test_the_country_the_candidate_chose_is_where_they_search() -> None:
    """A candidate who chose a country and no city still searches that country.

    The preference stores `EG`; a job board takes `Egypt`. With no location
    named, the chosen country is the only place the matrix can ask about.
    """
    matrix = expand(_prefs(eligibility_country="EG"))

    assert len(matrix.entries) == 1
    assert matrix.entries[0].query.location == "Egypt"


def test_no_location_and_no_country_searches_everywhere() -> None:
    """With neither chosen, nothing is sent - not an inferred home country."""
    matrix = expand(_prefs())

    assert len(matrix.entries) == 1
    assert matrix.entries[0].query.location is None


def test_a_named_location_wins_over_the_chosen_country() -> None:
    matrix = expand(_prefs(eligibility_country="EG", locations=("Cairo",)))

    assert [entry.query.location for entry in matrix.entries] == ["Cairo"]
