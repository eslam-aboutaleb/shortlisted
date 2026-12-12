"""Hard filters over the Job entity (spec §67).

Each filter is a composable `Specification`; the chain
applies them in the spec §67 order and every rejection
carries a machine-readable reason, so the UI can answer
"why was this excluded" without guessing.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.application.job.filters import (
    CompanyExclusionFilter,
    ComplexityFilter,
    EmploymentTypeFilter,
    ExperienceFilter,
    FilterReason,
    HardFilterChain,
    IncludedRoleFilter,
    LocationFilter,
    SeniorityFilter,
    TechnologyFilter,
    WorkplaceFilter,
)
from app.domain.common.clock import FrozenClock
from app.domain.common.ids import JobId
from app.domain.common.text_norm import Seniority
from app.domain.job.company import (
    CompanyRegistry,
    MatchMode,
)
from app.domain.job.job import (
    EmploymentType as JobEmploymentType,
)
from app.domain.job.job import (
    Job,
    RemoteType,
)
from app.domain.job.salary import SalaryInfo
from app.domain.job_search.preferences import (
    CompanyFilter,
    CompanyMatchMode,
    Complexity,
    EmploymentType,
    RemoteScope,
    SearchPreferences,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)


def _job(**overrides: object) -> Job:
    fields: dict[str, object] = {
        "id": JobId("job-1"),
        "source": "greenhouse",
        "source_job_id": "ext-1",
        "title": "Senior AI Engineer",
        "company": "Acme",
        "company_normalized": "acme",
        "location": ("Cairo", "Egypt"),
        "remote_type": RemoteType.ONSITE,
        "employment_type": JobEmploymentType.FULL_TIME,
        "seniority": Seniority.SENIOR,
        "salary": SalaryInfo(),
        "description": "Build the AI platform.",
        "requirements": (),
        "preferred_requirements": (),
        "skills": ("Python",),
        "posted_at": NOW - timedelta(days=1),
        "job_url": "https://example.com/jobs/1",
        "apply_url": None,
        "easy_apply": None,
        "raw_source_data": {},
        "fingerprint": "fp-1",
    }
    fields.update(overrides)
    return Job(**fields)  # type: ignore[arg-type]


def _prefs(**overrides: object) -> SearchPreferences:
    fields: dict[str, object] = {
        "included_roles": ("AI Engineer",),
        "max_age_days": 7,
    }
    fields.update(overrides)
    return SearchPreferences(**fields)  # type: ignore[arg-type]


def _chain(**overrides: object) -> HardFilterChain:
    fields: dict[str, object] = {"clock": FrozenClock(start=NOW)}
    fields.update(overrides)
    return HardFilterChain(**fields)  # type: ignore[arg-type]


def _apply(
    jobs: list[Job],
    prefs: SearchPreferences,
    chain: HardFilterChain | None = None,
) -> tuple[tuple[Job, ...], tuple[tuple[Job, tuple[str, ...]], ...]]:
    kept, rejected = (chain or _chain()).apply(jobs, prefs)
    return kept, tuple((rejection.job, rejection.reasons) for rejection in rejected)


# ---------------------------------------------------------------------------
# Freshness
# ---------------------------------------------------------------------------


async def test_a_fresh_posting_survives_the_freshness_filter() -> None:
    job = _job(posted_at=NOW - timedelta(days=1))
    kept, rejected = _apply([job], _prefs())
    assert kept == (job,)
    assert rejected == ()


async def test_a_posting_older_than_max_age_days_is_rejected() -> None:
    job = _job(posted_at=NOW - timedelta(days=8))
    kept, rejected = _apply([job], _prefs())
    assert kept == ()
    assert rejected == ((job, (FilterReason.STALE_POSTING,)),)


async def test_a_posting_exactly_at_max_age_days_survives() -> None:
    job = _job(posted_at=NOW - timedelta(days=7))
    kept, _ = _apply([job], _prefs())
    assert kept == (job,)


async def test_a_posting_without_a_date_cannot_be_verified_fresh() -> None:
    job = _job(posted_at=None)
    kept, rejected = _apply([job], _prefs())
    assert kept == ()
    assert rejected[0][1] == (FilterReason.STALE_POSTING,)


async def test_the_freshness_filter_uses_the_injected_clock() -> None:
    job = _job(posted_at=NOW - timedelta(days=2))
    later = FrozenClock(start=NOW + timedelta(days=10))
    kept, rejected = _apply([job], _prefs(), _chain(clock=later))
    assert kept == ()
    assert rejected[0][1] == (FilterReason.STALE_POSTING,)


async def test_a_naive_posted_at_is_coerced_not_raised() -> None:
    """A JSON-LD `datePosted` is naive: "2024-05-30", no offset.

    Subtracting it from the clock's aware instant raises `TypeError`,
    which aborts the whole cycle over one malformed posting. The
    coercion assumes a naive date is already UTC, which is what every
    source's `datePosted` means, so the posting is judged on its age.
    """
    old = _job(posted_at=(NOW - timedelta(days=200)).replace(tzinfo=None))
    recent = _job(posted_at=(NOW - timedelta(days=2)).replace(tzinfo=None))
    kept, rejected = _apply([old, recent], _prefs())
    assert kept == (recent,)
    assert rejected[0][1] == (FilterReason.STALE_POSTING,)


async def test_a_posting_dated_in_the_future_is_not_accepted_blindly() -> None:
    """A posting dated well ahead of the clock is not a fresh posting.

    The only innocent explanation is clock skew, so a small lead is
    tolerated as freshness and a large one is refused.
    """
    skewed = _job(posted_at=NOW + timedelta(hours=2))
    far_future = _job(posted_at=NOW + timedelta(days=30))
    kept, rejected = _apply([skewed, far_future], _prefs())
    assert kept == (skewed,)
    assert rejected == ((far_future, (FilterReason.FUTURE_POSTING,)),)


# ---------------------------------------------------------------------------
# Company exclusion
# ---------------------------------------------------------------------------


async def test_an_excluded_company_is_rejected() -> None:
    prefs = _prefs(excluded_companies=CompanyFilter(names=("Acme",)))
    job = _job(company="Acme Inc.", company_normalized="acme")
    kept, rejected = _apply([job], prefs)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.EXCLUDED_COMPANY,)


async def test_a_different_company_survives() -> None:
    prefs = _prefs(excluded_companies=CompanyFilter(names=("Acme",)))
    job = _job(company="Initech", company_normalized="initech")
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_exclusion_matches_the_normalized_identity() -> None:
    prefs = _prefs(excluded_companies=CompanyFilter(names=("ACME CORP",)))
    job = _job(company="acme", company_normalized="acme")
    kept, rejected = _apply([job], prefs)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.EXCLUDED_COMPANY,)


async def test_substring_mode_catches_a_name_inside_a_longer_one() -> None:
    prefs = _prefs(
        excluded_companies=CompanyFilter(
            names=("Acme",),
            mode=CompanyMatchMode.SUBSTRING,
        )
    )
    job = _job(company="Acme Corporation", company_normalized="acme")
    kept, rejected = _apply([job], prefs)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.EXCLUDED_COMPANY,)


async def test_regex_mode_matches_a_pattern() -> None:
    prefs = _prefs(
        excluded_companies=CompanyFilter(
            names=(r"^Acme\b",),
            mode=CompanyMatchMode.REGEX,
        )
    )
    job = _job(company="Acme Corp", company_normalized="acme")
    kept, rejected = _apply([job], prefs)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.EXCLUDED_COMPANY,)


async def test_parent_mode_excludes_the_subsidiary_of_an_excluded_company() -> None:
    registry = CompanyRegistry(entries=[("parent", "Alphabet", "Google")])
    prefs = _prefs(excluded_companies=CompanyFilter(names=("Alphabet",)))
    job = _job(company="Google", company_normalized="google")
    kept, rejected = _apply(
        [job],
        prefs,
        _chain(company_registry=registry, company_relation=MatchMode.PARENT),
    )
    assert kept == ()
    assert rejected[0][1] == (FilterReason.EXCLUDED_COMPANY,)


async def test_subsidiary_mode_excludes_the_parent_of_an_excluded_company() -> None:
    registry = CompanyRegistry(entries=[("parent", "Alphabet", "Google")])
    prefs = _prefs(excluded_companies=CompanyFilter(names=("Google",)))
    job = _job(company="Alphabet", company_normalized="alphabet")
    kept, rejected = _apply(
        [job],
        prefs,
        _chain(company_registry=registry, company_relation=MatchMode.SUBSIDIARY),
    )
    assert kept == ()
    assert rejected[0][1] == (FilterReason.EXCLUDED_COMPANY,)


async def test_without_a_registry_no_relation_is_matched() -> None:
    prefs = _prefs(excluded_companies=CompanyFilter(names=("Alphabet",)))
    job = _job(company="Google", company_normalized="google")
    kept, _ = _apply(
        [job],
        prefs,
        _chain(company_relation=MatchMode.PARENT),
    )
    assert kept == (job,)


async def test_the_exclusion_filter_is_usable_standalone() -> None:
    spec = CompanyExclusionFilter(("Acme",))
    assert not spec.is_satisfied_by(_job(company="Acme", company_normalized="acme"))
    assert spec.is_satisfied_by(_job(company="Initech", company_normalized="initech"))
    assert spec.reason == FilterReason.EXCLUDED_COMPANY


# ---------------------------------------------------------------------------
# Employment type
# ---------------------------------------------------------------------------


async def test_a_listed_employment_type_survives() -> None:
    prefs = _prefs(employment_types=(EmploymentType.FULL_TIME,))
    job = _job(employment_type=JobEmploymentType.FULL_TIME)
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_an_unlisted_employment_type_is_rejected() -> None:
    prefs = _prefs(employment_types=(EmploymentType.FULL_TIME,))
    job = _job(employment_type=JobEmploymentType.CONTRACT)
    kept, rejected = _apply([job], prefs)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.EMPLOYMENT_TYPE_MISMATCH,)


async def test_an_unknown_employment_type_never_satisfies() -> None:
    prefs = _prefs(employment_types=(EmploymentType.FULL_TIME,))
    job = _job(employment_type=JobEmploymentType.UNKNOWN)
    kept, rejected = _apply([job], prefs)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.EMPLOYMENT_TYPE_MISMATCH,)


async def test_an_other_employment_type_is_not_expressible_in_preferences() -> None:
    prefs = _prefs(employment_types=(EmploymentType.FULL_TIME,))
    job = _job(employment_type=JobEmploymentType.OTHER)
    kept, rejected = _apply([job], prefs)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.EMPLOYMENT_TYPE_MISMATCH,)


async def test_no_employment_types_means_no_constraint() -> None:
    prefs = _prefs()
    job = _job(employment_type=JobEmploymentType.FREELANCE)
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_the_employment_type_filter_is_usable_standalone() -> None:
    spec = EmploymentTypeFilter((EmploymentType.CONTRACT,))
    assert spec.is_satisfied_by(_job(employment_type=JobEmploymentType.CONTRACT))
    assert not spec.is_satisfied_by(_job(employment_type=JobEmploymentType.FULL_TIME))
    assert spec.reason == FilterReason.EMPLOYMENT_TYPE_MISMATCH


# ---------------------------------------------------------------------------
# Location + RemoteScope
# ---------------------------------------------------------------------------


async def test_a_remote_within_egypt_job_does_not_match_a_global_only_preference() -> None:
    prefs = _prefs(remote_scope=RemoteScope.GLOBAL)
    job = _job(remote_type=RemoteType.REMOTE, location=("Egypt",))
    kept, rejected = _apply([job], prefs)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.LOCATION_OUT_OF_SCOPE,)


async def test_a_worldwide_remote_job_matches_a_global_preference() -> None:
    prefs = _prefs(remote_scope=RemoteScope.GLOBAL)
    job = _job(remote_type=RemoteType.REMOTE, location=("Remote",))
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_an_unlocated_remote_job_matches_a_global_preference() -> None:
    prefs = _prefs(remote_scope=RemoteScope.GLOBAL)
    job = _job(remote_type=RemoteType.REMOTE, location=())
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_a_remote_within_egypt_job_matches_a_country_preference() -> None:
    prefs = _prefs(locations=("Egypt",), remote_scope=RemoteScope.COUNTRY)
    job = _job(remote_type=RemoteType.REMOTE, location=("Egypt",))
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_a_remote_job_outside_the_country_is_rejected() -> None:
    prefs = _prefs(locations=("Egypt",), remote_scope=RemoteScope.COUNTRY)
    job = _job(remote_type=RemoteType.REMOTE, location=("Germany",))
    kept, rejected = _apply([job], prefs)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.LOCATION_OUT_OF_SCOPE,)


async def test_a_worldwide_remote_job_matches_a_country_preference() -> None:
    prefs = _prefs(locations=("Egypt",), remote_scope=RemoteScope.COUNTRY)
    job = _job(remote_type=RemoteType.REMOTE, location=("Remote",))
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_an_onsite_job_in_a_listed_location_survives() -> None:
    prefs = _prefs(locations=("Cairo",), remote_scope=RemoteScope.COUNTRY)
    job = _job(remote_type=RemoteType.ONSITE, location=("Cairo", "Egypt"))
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_an_onsite_job_outside_the_listed_locations_is_rejected() -> None:
    prefs = _prefs(locations=("Cairo",), remote_scope=RemoteScope.COUNTRY)
    job = _job(remote_type=RemoteType.ONSITE, location=("Berlin",))
    kept, rejected = _apply([job], prefs)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.LOCATION_OUT_OF_SCOPE,)


async def test_a_hybrid_job_is_matched_by_location() -> None:
    prefs = _prefs(locations=("Cairo",))
    job = _job(remote_type=RemoteType.HYBRID, location=("Cairo",))
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_site_only_requires_an_exact_location_match() -> None:
    prefs = _prefs(locations=("Cairo",), remote_scope=RemoteScope.SITE_ONLY)
    exact = _job(remote_type=RemoteType.ONSITE, location=("Cairo",))
    fuzzy = _job(remote_type=RemoteType.ONSITE, location=("Cairo, Egypt",))
    kept, rejected = _apply([exact, fuzzy], prefs)
    assert kept == (exact,)
    assert rejected == ((fuzzy, (FilterReason.LOCATION_OUT_OF_SCOPE,)),)


async def test_site_only_rejects_a_remote_posting() -> None:
    """A worldwide remote posting is not an on-site one.

    The candidate asked for on-site work, so a remote posting is out of
    scope whatever its location says — an on-site-only preference must
    not be answered with a remote job.
    """
    prefs = _prefs(locations=("Cairo",), remote_scope=RemoteScope.SITE_ONLY)
    worldwide = _job(remote_type=RemoteType.REMOTE, location=())
    in_cairo = _job(remote_type=RemoteType.REMOTE, location=("Cairo",))
    kept, rejected = _apply([worldwide, in_cairo], prefs)
    assert kept == ()
    assert rejected == (
        (worldwide, (FilterReason.LOCATION_OUT_OF_SCOPE,)),
        (in_cairo, (FilterReason.LOCATION_OUT_OF_SCOPE,)),
    )


async def test_site_only_rejects_a_hybrid_posting() -> None:
    prefs = _prefs(locations=("Cairo",), remote_scope=RemoteScope.SITE_ONLY)
    job = _job(remote_type=RemoteType.HYBRID, location=("Cairo",))
    kept, rejected = _apply([job], prefs)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.LOCATION_OUT_OF_SCOPE,)


async def test_other_scopes_keep_hybrid_and_remote_matching() -> None:
    for scope in (RemoteScope.GLOBAL, RemoteScope.COUNTRY, RemoteScope.REGION, RemoteScope.UNKNOWN):
        prefs = _prefs(locations=("Cairo",), remote_scope=scope)
        hybrid = _job(remote_type=RemoteType.HYBRID, location=("Cairo",))
        kept, rejected = _apply([hybrid], prefs)
        assert kept == (hybrid,), scope
        assert rejected == ()

    # A remote posting naming a geography is country-scoped work, so it
    # matches a geography-aware scope and not a worldwide-only one.
    for scope in (RemoteScope.COUNTRY, RemoteScope.REGION, RemoteScope.UNKNOWN):
        prefs = _prefs(locations=("Cairo",), remote_scope=scope)
        remote = _job(remote_type=RemoteType.REMOTE, location=("Cairo",))
        kept, _ = _apply([remote], prefs)
        assert kept == (remote,), scope

    worldwide = _prefs(locations=("Cairo",), remote_scope=RemoteScope.GLOBAL)
    restricted = _job(remote_type=RemoteType.REMOTE, location=("Cairo",))
    kept, rejected = _apply([restricted], worldwide)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.LOCATION_OUT_OF_SCOPE,)


async def test_no_locations_and_unknown_scope_means_no_constraint() -> None:
    prefs = _prefs()
    job = _job(remote_type=RemoteType.ONSITE, location=("Antarctica",))
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_an_unknown_remote_type_never_satisfies_a_configured_scope() -> None:
    prefs = _prefs(locations=("Cairo",))
    job = _job(remote_type=RemoteType.UNKNOWN, location=("Cairo",))
    kept, rejected = _apply([job], prefs)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.LOCATION_OUT_OF_SCOPE,)


async def test_a_country_restricted_remote_job_fails_a_country_scope_with_no_locations() -> None:
    prefs = _prefs(remote_scope=RemoteScope.COUNTRY)
    job = _job(remote_type=RemoteType.REMOTE, location=("Egypt",))
    kept, rejected = _apply([job], prefs)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.LOCATION_OUT_OF_SCOPE,)


async def test_the_location_filter_is_usable_standalone() -> None:
    spec = LocationFilter(("Egypt",), RemoteScope.COUNTRY)
    assert spec.is_satisfied_by(_job(remote_type=RemoteType.REMOTE, location=("Egypt",)))
    assert not spec.is_satisfied_by(_job(remote_type=RemoteType.REMOTE, location=("Germany",)))
    assert spec.reason == FilterReason.LOCATION_OUT_OF_SCOPE


# ---------------------------------------------------------------------------
# Workplace arrangement
# ---------------------------------------------------------------------------


async def test_a_remote_preference_keeps_remote_and_drops_the_rest() -> None:
    prefs = _prefs(workplace_types=(RemoteType.REMOTE,))
    remote = _job(id=JobId("remote"), remote_type=RemoteType.REMOTE)
    hybrid = _job(id=JobId("hybrid"), remote_type=RemoteType.HYBRID)
    onsite = _job(id=JobId("onsite"), remote_type=RemoteType.ONSITE)
    kept, rejected = _apply([remote, hybrid, onsite], prefs)
    assert kept == (remote,)
    assert [job.id for job, _ in rejected] == [
        JobId("hybrid"),
        JobId("onsite"),
    ]
    assert all(reasons == (FilterReason.WORKPLACE_NOT_OFFERED,) for _, reasons in rejected)


async def test_an_unstated_arrangement_never_satisfies_a_remote_preference() -> None:
    prefs = _prefs(workplace_types=(RemoteType.REMOTE,))
    unknown = _job(id=JobId("unknown"), remote_type=RemoteType.UNKNOWN)
    kept, rejected = _apply([unknown], prefs)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.WORKPLACE_NOT_OFFERED,)


async def test_a_hybrid_or_remote_preference_admits_both() -> None:
    prefs = _prefs(workplace_types=(RemoteType.REMOTE, RemoteType.HYBRID))
    remote = _job(id=JobId("remote"), remote_type=RemoteType.REMOTE)
    hybrid = _job(id=JobId("hybrid"), remote_type=RemoteType.HYBRID)
    kept, _ = _apply([remote, hybrid], prefs)
    assert kept == (remote, hybrid)


async def test_no_workplace_preference_keeps_every_arrangement() -> None:
    prefs = _prefs()
    jobs = [
        _job(id=JobId("remote"), remote_type=RemoteType.REMOTE),
        _job(id=JobId("hybrid"), remote_type=RemoteType.HYBRID),
        _job(id=JobId("onsite"), remote_type=RemoteType.ONSITE),
        _job(id=JobId("unknown"), remote_type=RemoteType.UNKNOWN),
    ]
    kept, _ = _apply(jobs, prefs)
    assert kept == tuple(jobs)


async def test_the_workplace_filter_is_usable_standalone() -> None:
    spec = WorkplaceFilter((RemoteType.REMOTE,))
    assert spec.is_satisfied_by(_job(remote_type=RemoteType.REMOTE))
    assert not spec.is_satisfied_by(_job(remote_type=RemoteType.ONSITE))
    assert spec.reason == FilterReason.WORKPLACE_NOT_OFFERED


# ---------------------------------------------------------------------------
# Seniority floor
# ---------------------------------------------------------------------------


async def test_a_seniority_at_the_floor_survives() -> None:
    prefs = _prefs(seniority_levels=(Seniority.SENIOR,))
    job = _job(seniority=Seniority.SENIOR)
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_a_seniority_above_the_floor_survives() -> None:
    prefs = _prefs(seniority_levels=(Seniority.SENIOR,))
    job = _job(seniority=Seniority.LEAD)
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_a_seniority_below_the_floor_is_rejected() -> None:
    prefs = _prefs(seniority_levels=(Seniority.SENIOR,))
    job = _job(seniority=Seniority.JUNIOR)
    kept, rejected = _apply([job], prefs)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.SENIORITY_BELOW_FLOOR,)


async def test_an_unknown_seniority_never_satisfies_the_floor() -> None:
    prefs = _prefs(seniority_levels=(Seniority.INTERN,))
    job = _job(seniority=Seniority.UNKNOWN)
    kept, rejected = _apply([job], prefs)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.SENIORITY_BELOW_FLOOR,)


async def test_no_seniority_levels_means_no_constraint() -> None:
    prefs = _prefs()
    job = _job(seniority=Seniority.INTERN)
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_the_seniority_filter_is_usable_standalone() -> None:
    spec = SeniorityFilter((Seniority.MID,))
    assert spec.is_satisfied_by(_job(seniority=Seniority.MID))
    assert spec.is_satisfied_by(_job(seniority=Seniority.SENIOR))
    assert not spec.is_satisfied_by(_job(seniority=Seniority.JUNIOR))
    assert spec.reason == FilterReason.SENIORITY_BELOW_FLOOR


# ---------------------------------------------------------------------------
# Minimum experience years
# ---------------------------------------------------------------------------


async def test_a_job_meeting_the_experience_floor_survives() -> None:
    prefs = _prefs(min_experience_years=3)
    job = _job(requirements=("3+ years of Python",))
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_a_job_below_the_experience_floor_is_rejected() -> None:
    prefs = _prefs(min_experience_years=3)
    job = _job(requirements=("1 year of Python",))
    kept, rejected = _apply([job], prefs)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.EXPERIENCE_BELOW_MINIMUM,)


async def test_a_job_that_states_no_experience_requirement_is_kept() -> None:
    """Nothing stated is not the same thing as a requirement unmet.

    A listing that says nothing about years — a single-company board
    often carries no description at all — cannot be judged against
    the floor, and a floor that cannot be checked must not silently
    reject the posting. The stated requirement is what the filter
    enforces; silence is a gap to flag, not a veto.
    """
    prefs = _prefs(min_experience_years=5)
    silent = _job(requirements=(), description="", skills=("Python",))
    kept, rejected = _apply([silent], prefs)
    assert kept == (silent,)
    assert rejected == ()


async def test_an_experience_requirement_stated_in_the_description_is_enforced() -> None:
    prefs = _prefs(min_experience_years=6)
    job = _job(requirements=(), description="5+ years of Python required.")
    kept, rejected = _apply([job], prefs)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.EXPERIENCE_BELOW_MINIMUM,)


async def test_the_strongest_stated_requirement_governs() -> None:
    prefs = _prefs(min_experience_years=3)
    job = _job(requirements=("2+ years Python", "5+ years backend"))
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_the_strongest_requirement_below_the_floor_is_rejected() -> None:
    prefs = _prefs(min_experience_years=5)
    job = _job(requirements=("2+ years Python", "3+ years backend"))
    kept, rejected = _apply([job], prefs)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.EXPERIENCE_BELOW_MINIMUM,)


async def test_a_job_stating_no_requirement_cannot_be_verified_and_is_kept() -> None:
    prefs = _prefs(min_experience_years=1)
    job = _job(requirements=())
    kept, rejected = _apply([job], prefs)
    assert kept == (job,)
    assert rejected == ()


async def test_months_are_converted_to_years() -> None:
    prefs = _prefs(min_experience_years=2)
    job = _job(requirements=("24 months of Python",))
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_zero_minimum_experience_means_no_constraint() -> None:
    prefs = _prefs(min_experience_years=0)
    job = _job(requirements=())
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_the_experience_filter_is_usable_standalone() -> None:
    spec = ExperienceFilter(2)
    assert spec.is_satisfied_by(_job(requirements=("2 years Python",)))
    assert not spec.is_satisfied_by(_job(requirements=("1 year Python",)))
    assert spec.reason == FilterReason.EXPERIENCE_BELOW_MINIMUM


# ---------------------------------------------------------------------------
# Required technologies
# ---------------------------------------------------------------------------


async def test_a_job_with_every_required_technology_survives() -> None:
    prefs = _prefs(technologies=("Python", "Django"))
    job = _job(skills=("Python", "Django"))
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_a_job_missing_a_required_technology_is_rejected() -> None:
    prefs = _prefs(technologies=("Python", "Django"))
    job = _job(skills=("Python",))
    kept, rejected = _apply([job], prefs)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.MISSING_TECHNOLOGY,)


async def test_technology_matching_is_token_based_not_substring() -> None:
    prefs = _prefs(technologies=("Java",))
    job = _job(skills=("JavaScript",))
    kept, rejected = _apply([job], prefs)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.MISSING_TECHNOLOGY,)


async def test_a_multi_word_technology_matches_a_token_sequence() -> None:
    prefs = _prefs(technologies=("machine learning",))
    job = _job(skills=("python", "machine-learning", "ops"))
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_technologies_are_matched_in_requirements_too() -> None:
    prefs = _prefs(technologies=("Kubernetes",))
    job = _job(skills=(), requirements=("Kubernetes experience",))
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_a_description_only_posting_matches_its_technologies() -> None:
    """A listing with no tags and no requirement lines still matches.

    Boards that return a bare description ("Python, Django, Postgres")
    carry every required technology in that description, so the corpus
    reads it instead of returning an empty set and rejecting the
    posting for a technology it names.
    """
    prefs = _prefs(technologies=("Python",))
    job = _job(
        skills=(),
        requirements=(),
        preferred_requirements=(),
        description="You will build Python services.",
    )
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_the_description_corpus_stays_token_scoped() -> None:
    """A description widens the corpus, not into substring matching."""
    prefs = _prefs(technologies=("Java",))
    job = _job(skills=(), requirements=(), description="JavaScript experience required.")
    kept, rejected = _apply([job], prefs)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.MISSING_TECHNOLOGY,)


async def test_no_technologies_means_no_constraint() -> None:
    prefs = _prefs()
    job = _job(skills=())
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_the_technology_filter_is_usable_standalone() -> None:
    spec = TechnologyFilter(("Python",))
    assert spec.is_satisfied_by(_job(skills=("Python",)))
    assert not spec.is_satisfied_by(_job(skills=("Go",)))
    assert spec.reason == FilterReason.MISSING_TECHNOLOGY


# ---------------------------------------------------------------------------
# Complexity ceiling
# ---------------------------------------------------------------------------


async def test_a_simple_job_survives_a_simple_ceiling() -> None:
    prefs = _prefs(complexity_ceiling=Complexity.SIMPLE)
    job = _job(description="A simple scripting task.")
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_a_complex_job_is_rejected_by_a_simple_ceiling() -> None:
    prefs = _prefs(complexity_ceiling=Complexity.SIMPLE)
    job = _job(description="Distributed systems with system design.")
    kept, rejected = _apply([job], prefs)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.COMPLEXITY_ABOVE_CEILING,)


async def test_an_unmarked_job_is_treated_as_moderate() -> None:
    prefs = _prefs(complexity_ceiling=Complexity.SIMPLE)
    job = _job(description="Build the thing.")
    kept, rejected = _apply([job], prefs)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.COMPLEXITY_ABOVE_CEILING,)


async def test_a_moderate_ceiling_passes_an_unmarked_job() -> None:
    prefs = _prefs(complexity_ceiling=Complexity.MODERATE)
    job = _job(description="Build the thing.")
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_a_complex_ceiling_passes_everything() -> None:
    prefs = _prefs(complexity_ceiling=Complexity.COMPLEX)
    job = _job(description="Distributed systems with system design.")
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_an_unknown_ceiling_means_no_constraint() -> None:
    prefs = _prefs(complexity_ceiling=Complexity.UNKNOWN)
    job = _job(description="Distributed systems with system design.")
    kept, _ = _apply([job], prefs)
    assert kept == (job,)


async def test_the_complexity_filter_is_usable_standalone() -> None:
    spec = ComplexityFilter(Complexity.SIMPLE)
    assert spec.is_satisfied_by(_job(description="A simple task."))
    assert not spec.is_satisfied_by(_job(description="A coding challenge."))
    assert spec.reason == FilterReason.COMPLEXITY_ABOVE_CEILING


# ---------------------------------------------------------------------------
# The composed chain
# ---------------------------------------------------------------------------


async def test_default_preferences_keep_everything() -> None:
    jobs = [_job(id=JobId(f"job-{index}")) for index in range(5)]
    kept, rejected = _apply(jobs, _prefs())
    assert kept == tuple(jobs)
    assert rejected == ()


async def test_the_chain_reports_every_reason_in_spec_order() -> None:
    prefs = _prefs(
        max_age_days=1,
        seniority_levels=(Seniority.LEAD,),
        technologies=("Go",),
    )
    job = _job(
        posted_at=NOW - timedelta(days=5),
        seniority=Seniority.JUNIOR,
        skills=("Python",),
    )
    kept, rejected = _apply([job], prefs)
    assert kept == ()
    assert rejected[0][1] == (
        FilterReason.STALE_POSTING,
        FilterReason.SENIORITY_BELOW_FLOOR,
        FilterReason.MISSING_TECHNOLOGY,
    )


def test_a_posting_sharing_a_role_token_survives() -> None:
    job = _job(title="Staff AI Engineer", skills=())
    assert IncludedRoleFilter(("AI Engineer",)).is_satisfied_by(job)


def test_role_matching_is_token_based_not_substring() -> None:
    # "ai" is a token in the query; it must not match inside "SCAILE".
    job = _job(title="SCAILE Platform Manager", skills=())
    assert not IncludedRoleFilter(("AI",)).is_satisfied_by(job)


def test_a_posting_sharing_a_role_family_survives() -> None:
    # "ml" and "machine learning" are the same role family.
    job = _job(title="Machine Learning Platform Scientist", skills=())
    assert IncludedRoleFilter(("ML",)).is_satisfied_by(job)


def test_a_role_token_in_the_skills_survives() -> None:
    job = _job(title="Platform Specialist", skills=("machine learning",))
    assert IncludedRoleFilter(("AI Engineer",)).is_satisfied_by(job)


def test_a_posting_outside_every_included_role_is_rejected() -> None:
    job = _job(title="WordPress Theme & Plugin Developer", skills=("WordPress",))
    spec = IncludedRoleFilter(("AI Engineer",))
    assert not spec.is_satisfied_by(job)
    assert spec.reason_for(job) == FilterReason.OUTSIDE_INCLUDED_ROLES


def test_no_included_roles_means_no_constraint() -> None:
    job = _job(title="WordPress Theme & Plugin Developer", skills=())
    assert IncludedRoleFilter(()).is_satisfied_by(job)


async def test_the_chain_rejects_a_posting_outside_the_included_roles() -> None:
    prefs = _prefs()
    job = _job(title="Channel Director EMEA", skills=("sales",))
    kept, rejected = _apply([job], prefs)
    assert kept == ()
    assert rejected[0][1] == (FilterReason.OUTSIDE_INCLUDED_ROLES,)


async def test_the_chain_partitions_its_input() -> None:
    prefs = _prefs(seniority_levels=(Seniority.SENIOR,))
    senior = _job(id=JobId("senior"), seniority=Seniority.SENIOR)
    junior = _job(id=JobId("junior"), seniority=Seniority.JUNIOR)
    kept, rejected = _apply([senior, junior], prefs)
    assert kept == (senior,)
    assert rejected == ((junior, (FilterReason.SENIORITY_BELOW_FLOOR,)),)


async def test_the_chain_is_empty_without_preferences() -> None:
    chain = _chain()
    assert chain.specifications(_prefs()) != ()
    # Ten spec §67 filters plus the sponsorship policy, which is
    # composed last and is inert under the default `ignore`.
    assert len(chain.specifications(_prefs())) == 11


def test_us_location_label_does_not_hide_worldwide_work():

    job = Job(
        id=JobId("world"),
        fingerprint="world",
        source="fixture",
        source_job_id="world",
        job_url="https://example.test/world",
        title="Engineer",
        company="US company",
        company_normalized="us company",
        description="US employer hiring remote engineers worldwide.",
        remote_type=RemoteType.REMOTE,
        location=("United States",),
    )
    assert LocationFilter(("United States",), RemoteScope.GLOBAL).is_satisfied_by(job)
    assert not LocationFilter(("United States",), RemoteScope.GLOBAL, False).is_satisfied_by(job)
