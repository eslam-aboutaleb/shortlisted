"""Requested search criteria, actual listing checks and explainable query ordering."""

from dataclasses import replace
from datetime import timedelta

import pytest
from tests.unit.application.job.test_discovery import NOW, FakeFXRateProvider, _raw_job

from app.application.job.discovery import normalize_raw_job
from app.application.job.search_intent import requested_criteria, search_preferences
from app.application.job.search_review import review_search_listing
from app.application.matching.ranking import JobRanker
from app.domain.common.clock import FrozenClock, SequentialGenerator
from app.domain.job_search.preferences import CompanyFilter, SearchPreferences

pytestmark = pytest.mark.unit


def test_typed_country_and_remote_search_do_not_invent_an_office_or_clear_saved_constraints():
    saved = replace(
        SearchPreferences.defaults(),
        excluded_companies=CompanyFilter(names=("Excluded Employer",)),
        salary_floors={("USD", "YEAR"): 80000},
    )
    criteria = {"roles": ["Python"], "workplace_types": ["REMOTE"], "eligibility_country": "EG"}
    effective = search_preferences(
        saved, query="Find remote Python roles accepting Egypt", criteria=criteria
    )
    assert effective.included_roles == ("Python",)
    assert effective.workplace_types == ("REMOTE",)
    assert effective.locations == ()
    assert effective.excluded_companies == saved.excluded_companies
    assert effective.salary_floors == saved.salary_floors
    requested = requested_criteria(criteria)
    assert requested["eligibility_country"] == "EG"
    assert requested["locations"] is None
    assert requested["salary_minimum"] is None
    assert "personal_work_authorization" in requested["unknown_fields"]


def test_query_order_uses_named_terms_before_recency_and_never_invents_a_fit_score():
    ids = SequentialGenerator("query")
    matching = normalize_raw_job(_raw_job(index=1, title="Python Engineer"), id_generator=ids)
    newest = normalize_raw_job(_raw_job(index=2, title="Designer"), id_generator=ids)
    newest = replace(newest, posted_at=NOW)
    older = replace(matching, id="older", fingerprint="older", posted_at=NOW - timedelta(days=2))
    ranked = JobRanker.rank_by_query(
        [newest, older, matching], preferences=SearchPreferences(included_roles=("Python",))
    )
    assert [entry.job.id for entry in ranked] == [matching.id, older.id, newest.id]
    assert ranked[0].matched_terms == ("python",)
    assert "Personal fit has not been scored" in ranked[0].reasons
    assert not hasattr(ranked[0], "fit_score")


def test_a_query_word_in_the_title_outweighs_the_same_words_in_a_long_description():
    """A finance role whose description mentions python and machine learning must not
    outrank the engineering role the candidate asked for."""
    ids = SequentialGenerator("title")
    engineer = normalize_raw_job(
        _raw_job(index=1, title="Python Machine Learning Engineer"), id_generator=ids
    )
    mentions = normalize_raw_job(_raw_job(index=2, title="Payroll Analyst"), id_generator=ids)
    mentions = replace(
        mentions,
        description="python machine learning engineer python machine learning engineer",
        posted_at=NOW,
    )
    engineer = replace(engineer, description="Build services.", posted_at=NOW - timedelta(days=30))
    ranked = JobRanker.rank_by_query(
        [mentions, engineer],
        preferences=SearchPreferences(included_roles=("Python", "Machine Learning", "Engineer")),
    )
    assert [entry.job.id for entry in ranked] == [engineer.id, mentions.id]


@pytest.mark.parametrize(
    ("status", "geography", "employer", "salary", "expected"),
    [
        ("refreshed", "confirmed", "Allowed", None, None),
        ("unknown", "unknown", "Allowed", None, None),
        ("closed", "unknown", "Allowed", None, "listing_closed"),
        ("identity_changed", "unknown", "Allowed", None, "listing_identity_changed"),
        ("refreshed", "excluded", "Allowed", None, "geographic_hiring_excluded"),
        (
            "refreshed",
            "confirmed",
            "Excluded Employer Inc.",
            None,
            "current_employer_or_domain_exclusion",
        ),
        ("refreshed", "confirmed", "Allowed", "$1000 per year", "salary_below_saved_constraint"),
    ],
)
async def test_hard_vetoes_are_separate_from_unknown_personal_authorization(
    status, geography, employer, salary, expected
):
    job = normalize_raw_job(
        _raw_job(index=1, company=employer, salary_raw=salary, currency_raw="USD"),
        id_generator=SequentialGenerator("review"),
    )
    job = replace(
        job,
        raw_source_data={
            "agent_listing_evidence": {
                "status": status,
                "geographic_eligibility": {"state": geography, "country": "EG"},
            }
        },
    )
    preferences = SearchPreferences(salary_floors={("USD", "YEAR"): 80000})
    current = replace(preferences, excluded_companies=CompanyFilter(names=("Excluded Employer",)))
    result = await review_search_listing(
        job,
        preferences=preferences,
        current_preferences=current,
        policy=None,
        fx=FakeFXRateProvider(),
        clock=FrozenClock(NOW),
    )
    assert (expected in result.reasons) if expected else not result.reasons
    assert result.checks["personal_work_authorization"] == "unknown"
    assert result.checks["fit"] == "unscored"
    assert result.checks["automatic_submission_authorized"] is False


def test_a_title_in_the_candidates_own_role_family_outranks_one_their_skills_only_imply():
    """The CV's headline role outranks its tool list: an AI title before an infra one."""
    ids = SequentialGenerator("primary")
    infra = replace(
        normalize_raw_job(_raw_job(index=1, title="Site Reliability Engineer"), id_generator=ids),
        posted_at=NOW,
    )
    backend = replace(
        normalize_raw_job(_raw_job(index=2, title="Backend Engineer"), id_generator=ids),
        posted_at=NOW,
    )
    ai = replace(
        normalize_raw_job(_raw_job(index=3, title="AI Engineer"), id_generator=ids),
        posted_at=NOW,
    )
    preferences = SearchPreferences(included_roles=("AI Engineer", "Python", "Terraform"))

    # The infra posting's description names every skill the CV lists; that must
    # not outrank the title the candidate says they hold.
    infra = replace(
        infra,
        description="python terraform docker cloud infrastructure deployment models ai",
    )
    without_primary = JobRanker.rank_by_query([infra, backend, ai], preferences=preferences)
    ranked = JobRanker.rank_by_query(
        [infra, backend, ai], preferences=preferences, primary_families=frozenset({"data"})
    )

    assert next(entry.job.id for entry in ranked) == ai.id
    assert ranked[0].in_primary_family == 1
    assert all(entry.in_primary_family == 0 for entry in ranked[1:])
    assert sorted(entry.job.id for entry in without_primary) == sorted(
        entry.job.id for entry in ranked
    )
