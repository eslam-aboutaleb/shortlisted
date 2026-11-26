"""Search preferences value object (spec §56).

The configuration is persisted and never hard-coded: defaults
come from one place, every field is validated with a named
error, and serialization round-trips losslessly so a saved
configuration survives a restart with its meaning intact.
"""

from __future__ import annotations

import json

import pytest
from hypothesis import given
from hypothesis import settings as hyp_settings
from hypothesis import strategies as st

from app.domain.common.errors import PermanentError
from app.domain.common.money import SalaryPeriod
from app.domain.common.text_norm import Seniority
from app.domain.job.workplace import RemoteType
from app.domain.job_search.preferences import (
    DEFAULT_MAX_AGE_DAYS,
    MAX_DISCOVER,
    MAX_PREPARE,
    MAX_SHORTLIST,
    MAX_SUBMIT,
    CompanyFilter,
    CompanyMatchMode,
    Complexity,
    EmploymentType,
    RemoteScope,
    SearchLimits,
    SearchPreferences,
)

pytestmark = pytest.mark.unit


def _nonblank() -> st.SearchStrategy[str]:
    return st.text(min_size=1).filter(lambda text: bool(text.strip()))


def _currency() -> st.SearchStrategy[str]:
    return st.from_regex(r"[A-Z]{3}", fullmatch=True)


def _period() -> st.SearchStrategy[str]:
    return st.sampled_from(
        [period.value for period in SalaryPeriod if period is not SalaryPeriod.UNKNOWN]
    )


def _roles_pair() -> st.SearchStrategy[tuple[list[str], list[str]]]:
    """Included roles, plus exclusions disjoint from them.

    An empty include list forbids exclusions entirely: excluding
    roles is only meaningful relative to what is wanted.
    """
    return st.lists(_nonblank(), max_size=5).flatmap(
        lambda included: st.tuples(
            st.just(included),
            st.lists(_nonblank().filter(lambda role: role not in included), max_size=3)
            if included
            else st.just([]),
        )
    )


def _company_filter() -> st.SearchStrategy[CompanyFilter]:
    return st.fixed_dictionaries(
        {"mode": st.sampled_from(list(CompanyMatchMode))}
    ).flatmap(
        lambda chosen: st.fixed_dictionaries(
            {
                "mode": st.just(chosen["mode"]),
                # Any string over this alphabet is a valid regex, so
                # REGEX mode never generates an uncompilable pattern.
                "names": st.lists(
                    st.text(alphabet="ab.", min_size=1)
                    if chosen["mode"] is CompanyMatchMode.REGEX
                    else _nonblank(),
                    max_size=4,
                ),
            }
        ).map(lambda data: CompanyFilter(names=tuple(data["names"]), mode=data["mode"]))
    )


def _limits() -> st.SearchStrategy[SearchLimits]:
    return st.fixed_dictionaries(
        {
            "discover": st.integers(min_value=0, max_value=MAX_DISCOVER),
            "shortlist": st.integers(min_value=0, max_value=MAX_SHORTLIST),
            "prepare": st.integers(min_value=0, max_value=MAX_PREPARE),
            "submit": st.integers(min_value=0, max_value=MAX_SUBMIT),
        }
    ).map(
        lambda data: SearchLimits(
            discover=data["discover"],
            shortlist=data["shortlist"],
            prepare=data["prepare"],
            submit=data["submit"],
        )
    )


def _preferences() -> st.SearchStrategy[SearchPreferences]:
    """Generate only valid preferences, so round-trips never raise."""
    return st.fixed_dictionaries(
        {
            "roles": _roles_pair(),
            "role_aliases": st.dictionaries(_nonblank(), _nonblank(), max_size=5),
            "locations": st.lists(_nonblank(), max_size=5),
            "remote_scope": st.sampled_from(list(RemoteScope)),
            "employment_types": st.lists(
                st.sampled_from(list(EmploymentType)), max_size=4, unique=True
            ),
            "seniority_levels": st.lists(
                st.sampled_from(list(Seniority)), max_size=4, unique=True
            ),
            # `UNKNOWN` is excluded because the normaliser drops it: a
            # generated value that the constructor does not keep is a value
            # no round trip can reproduce.
            "workplace_types": st.lists(
                st.sampled_from([m for m in RemoteType if m is not RemoteType.UNKNOWN]),
                max_size=3,
                unique=True,
            ),
            "min_experience_years": st.integers(min_value=0, max_value=40),
            "salary_floors": st.dictionaries(
                st.tuples(_currency(), _period()),
                st.integers(min_value=0, max_value=1_000_000),
                max_size=5,
            ),
            "require_disclosed_salary": st.booleans(),
            "excluded_companies": _company_filter(),
            "preferred_companies": _company_filter(),
            "max_age_days": st.integers(min_value=1, max_value=365),
            "complexity_ceiling": st.sampled_from(list(Complexity)),
            "technologies": st.lists(_nonblank(), max_size=5),
            "languages": st.lists(_nonblank(), max_size=5),
            "industries": st.lists(_nonblank(), max_size=5),
            "limits": _limits(),
        }
    ).map(
        lambda data: SearchPreferences(
            included_roles=tuple(data["roles"][0]),
            excluded_roles=tuple(data["roles"][1]),
            role_aliases=data["role_aliases"],
            locations=tuple(data["locations"]),
            remote_scope=data["remote_scope"],
            employment_types=tuple(data["employment_types"]),
            seniority_levels=tuple(data["seniority_levels"]),
            workplace_types=tuple(data["workplace_types"]),
            min_experience_years=data["min_experience_years"],
            salary_floors=data["salary_floors"],
            require_disclosed_salary=data["require_disclosed_salary"],
            excluded_companies=data["excluded_companies"],
            preferred_companies=data["preferred_companies"],
            max_age_days=data["max_age_days"],
            complexity_ceiling=data["complexity_ceiling"],
            technologies=tuple(data["technologies"]),
            languages=tuple(data["languages"]),
            industries=tuple(data["industries"]),
            limits=data["limits"],
        )
    )


def _full_preferences() -> SearchPreferences:
    """A fully populated configuration, for deterministic tests."""
    return SearchPreferences(
        included_roles=("Software Engineer", "Backend Developer"),
        excluded_roles=("Recruiter", "Account Manager"),
        role_aliases={"swe": "Software Engineer", "backend": "Backend Developer"},
        locations=("Berlin", "Remote"),
        remote_scope=RemoteScope.COUNTRY,
        employment_types=(EmploymentType.FULL_TIME, EmploymentType.CONTRACT),
        seniority_levels=(Seniority.MID, Seniority.SENIOR),
        workplace_types=(RemoteType.REMOTE, RemoteType.HYBRID),
        min_experience_years=3,
        salary_floors={("USD", "YEAR"): 120_000, ("EUR", "MONTH"): 8_000},
        require_disclosed_salary=True,
        excluded_companies=CompanyFilter(
            names=("Acme",), mode=CompanyMatchMode.SUBSTRING
        ),
        preferred_companies=CompanyFilter(
            names=("Globex",), mode=CompanyMatchMode.EXACT
        ),
        max_age_days=3,
        complexity_ceiling=Complexity.MODERATE,
        technologies=("Python", "FastAPI"),
        languages=("English",),
        industries=("Fintech",),
        limits=SearchLimits(discover=100, shortlist=50, prepare=20, submit=10),
    )


class TestRoundTrip:
    @hyp_settings(max_examples=100, deadline=None)
    @given(prefs=_preferences())
    def test_dict_round_trip_is_lossless(self, prefs: SearchPreferences) -> None:
        assert SearchPreferences.from_dict(prefs.to_dict()) == prefs

    @hyp_settings(max_examples=100, deadline=None)
    @given(prefs=_preferences())
    def test_yaml_round_trip_is_lossless(self, prefs: SearchPreferences) -> None:
        assert SearchPreferences.from_yaml(prefs.to_yaml()) == prefs

    def test_fully_populated_round_trip(self) -> None:
        prefs = _full_preferences()
        assert SearchPreferences.from_dict(prefs.to_dict()) == prefs
        assert SearchPreferences.from_yaml(prefs.to_yaml()) == prefs

    def test_to_dict_is_json_serializable(self) -> None:
        json.dumps(_full_preferences().to_dict())

    def test_to_dict_contains_only_json_types(self) -> None:
        def check(value: object) -> None:
            assert not isinstance(value, (set, frozenset, bytes))
            if isinstance(value, dict):
                for key, item in value.items():
                    assert isinstance(key, str)
                    check(item)
            elif isinstance(value, list):
                for item in value:
                    check(item)

        check(_full_preferences().to_dict())


class TestSerialization:
    def test_salary_floors_use_currency_period_keys(self) -> None:
        data = _full_preferences().to_dict()
        assert data["salary_floors"] == {"USD/YEAR": 120000, "EUR/MONTH": 8000}

    def test_enums_are_serialized_as_values(self) -> None:
        data = _full_preferences().to_dict()
        assert data["remote_scope"] == "country"
        assert data["complexity_ceiling"] == "moderate"
        assert data["employment_types"] == ["full_time", "contract"]
        assert data["seniority_levels"] == ["MID", "SENIOR"]

    def test_from_dict_ignores_unknown_keys(self) -> None:
        data = _full_preferences().to_dict()
        data["future_field"] = {"anything": True}
        assert SearchPreferences.from_dict(data) == _full_preferences()

    def test_from_dict_accepts_partial_payloads(self) -> None:
        prefs = SearchPreferences.from_dict({"included_roles": ["Engineer"]})
        assert prefs.included_roles == ("Engineer",)
        assert prefs.limits == SearchLimits()
        assert prefs.remote_scope is RemoteScope.UNKNOWN
        assert prefs.max_age_days == DEFAULT_MAX_AGE_DAYS

    def test_from_dict_rejects_non_mapping(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences.from_dict(["not", "a", "mapping"])

    def test_from_dict_rejects_malformed_salary_key(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences.from_dict({"salary_floors": {"USD": 100}})

    def test_from_dict_rejects_non_list_roles(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences.from_dict({"included_roles": "engineer"})

    def test_from_dict_rejects_non_mapping_limits(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences.from_dict({"limits": [1, 2, 3, 4]})

    def test_from_dict_rejects_bad_company_filter(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences.from_dict({"preferred_companies": "Globex"})

    def test_from_yaml_rejects_malformed_yaml(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences.from_yaml("included_roles: [unclosed")


class TestNormalization:
    def test_currency_and_period_are_normalized(self) -> None:
        prefs = SearchPreferences(salary_floors={("usd", "year"): 100})
        assert prefs.salary_floors == {("USD", "YEAR"): 100}

    def test_enum_values_are_coerced_from_strings(self) -> None:
        prefs = SearchPreferences(remote_scope="country")
        assert prefs.remote_scope is RemoteScope.COUNTRY
        prefs = SearchPreferences(complexity_ceiling="COMPLEX")
        assert prefs.complexity_ceiling is Complexity.COMPLEX

    def test_enum_lists_are_coerced_from_strings(self) -> None:
        prefs = SearchPreferences(employment_types=("full_time", "PART_TIME"))
        assert prefs.employment_types == (
            EmploymentType.FULL_TIME,
            EmploymentType.PART_TIME,
        )

    def test_sequences_are_coerced_to_tuples(self) -> None:
        prefs = SearchPreferences(included_roles=["Engineer"])
        assert prefs.included_roles == ("Engineer",)
        assert isinstance(prefs.included_roles, tuple)


class TestValidation:
    def test_negative_limit_raises(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences(limits=SearchLimits(discover=-1))

    def test_limit_above_max_raises(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences(limits=SearchLimits(submit=MAX_SUBMIT + 1))

    def test_each_limit_has_its_own_bound(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences(limits=SearchLimits(discover=MAX_DISCOVER + 1))
        with pytest.raises(PermanentError):
            SearchPreferences(limits=SearchLimits(shortlist=MAX_SHORTLIST + 1))
        with pytest.raises(PermanentError):
            SearchPreferences(limits=SearchLimits(prepare=MAX_PREPARE + 1))

    def test_zero_limits_are_allowed(self) -> None:
        prefs = SearchPreferences(
            limits=SearchLimits(discover=0, shortlist=0, prepare=0, submit=0)
        )
        assert prefs.limits.discover == 0

    def test_negative_salary_floor_raises(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences(salary_floors={("USD", "YEAR"): -1})

    def test_unknown_currency_raises(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences(salary_floors={("USDD", "YEAR"): 100})
        with pytest.raises(PermanentError):
            SearchPreferences(salary_floors={("us", "YEAR"): 100})

    def test_unknown_period_raises(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences(salary_floors={("USD", "FORTNIGHT"): 100})

    def test_unknown_period_enum_raises(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences(salary_floors={("USD", "UNKNOWN"): 100})

    def test_non_integer_floor_raises(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences(salary_floors={("USD", "YEAR"): "100"})

    def test_malformed_floor_key_raises(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences(salary_floors={"USD": 100})

    def test_empty_include_with_exclude_raises(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences(excluded_roles=("recruiter",))

    def test_role_in_both_lists_raises(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences(
                included_roles=("engineer",), excluded_roles=("engineer",)
            )

    def test_blank_role_raises(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences(included_roles=("  ",))

    def test_blank_location_raises(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences(locations=("",))

    def test_blank_technology_raises(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences(technologies=("\t",))

    def test_blank_alias_key_or_value_raises(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences(role_aliases={"": "Engineer"})
        with pytest.raises(PermanentError):
            SearchPreferences(role_aliases={"swe": "  "})

    def test_negative_experience_raises(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences(min_experience_years=-1)

    def test_non_integer_experience_raises(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences(min_experience_years="3")

    def test_non_positive_freshness_raises(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences(max_age_days=0)

    def test_unknown_remote_scope_raises(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences(remote_scope="galactic")

    def test_unknown_employment_type_raises(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences(employment_types=("zero-gravity",))

    def test_unknown_seniority_raises(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences(seniority_levels=("galaxy-brain",))

    def test_unknown_complexity_raises(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences(complexity_ceiling="impossible")

    def test_invalid_company_regex_raises(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences(
                excluded_companies=CompanyFilter(
                    names=("acme(",), mode=CompanyMatchMode.REGEX
                )
            )

    def test_blank_company_name_raises(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences(preferred_companies=CompanyFilter(names=("",)))

    def test_non_boolean_disclosure_flag_raises(self) -> None:
        with pytest.raises(PermanentError):
            SearchPreferences(require_disclosed_salary="yes")

    def test_errors_carry_field_details(self) -> None:
        with pytest.raises(PermanentError) as raised:
            SearchPreferences(limits=SearchLimits(discover=-1))
        assert raised.value.details["field"] == "limits.discover"
        assert raised.value.details["value"] == -1
        assert raised.value.details["minimum"] == 0

    def test_errors_are_permanent(self) -> None:
        with pytest.raises(PermanentError) as raised:
            SearchPreferences(max_age_days=0)
        assert raised.value.code == "permanent"


class TestDefaults:
    def test_defaults_round_trip(self) -> None:
        prefs = SearchPreferences.defaults()
        assert SearchPreferences.from_dict(prefs.to_dict()) == prefs
        assert SearchPreferences.from_yaml(prefs.to_yaml()) == prefs

    def test_defaults_are_the_documented_baseline(self) -> None:
        prefs = SearchPreferences.defaults()
        assert prefs.included_roles == ()
        assert prefs.excluded_roles == ()
        assert prefs.role_aliases == {}
        assert prefs.locations == ()
        assert prefs.remote_scope is RemoteScope.UNKNOWN
        assert prefs.employment_types == ()
        assert prefs.seniority_levels == ()
        assert prefs.min_experience_years == 0
        assert prefs.salary_floors == {}
        assert prefs.require_disclosed_salary is False
        assert prefs.excluded_companies == CompanyFilter()
        assert prefs.preferred_companies == CompanyFilter()
        assert prefs.max_age_days == DEFAULT_MAX_AGE_DAYS
        assert prefs.complexity_ceiling is Complexity.UNKNOWN
        assert prefs.technologies == ()
        assert prefs.languages == ()
        assert prefs.industries == ()
        assert prefs.limits == SearchLimits()

    def test_defaults_are_independent_instances(self) -> None:
        first = SearchPreferences.defaults()
        second = SearchPreferences.defaults()
        assert first == second
        assert first is not second


class TestImmutability:
    def test_preferences_are_frozen(self) -> None:
        prefs = SearchPreferences.defaults()
        with pytest.raises(AttributeError):
            prefs.max_age_days = 1

    def test_limits_are_frozen(self) -> None:
        limits = SearchLimits()
        with pytest.raises(AttributeError):
            limits.discover = 1

    def test_company_filter_is_frozen(self) -> None:
        company_filter = CompanyFilter()
        with pytest.raises(AttributeError):
            company_filter.mode = CompanyMatchMode.EXACT
