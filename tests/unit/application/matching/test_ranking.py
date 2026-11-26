"""The final ranking (spec §68).

The ranker combines the fit analysis with the posting's
attributes and the user's preferences into one weighted
score, explains every ranking in human-readable reasons,
and orders deterministically: weighted score, then
newest-first, then fingerprint. The clock and the random
source are injected, so the whole computation is
reproducible.

A posting is *rankable* only when it was analyzed
(confidence > 0: the pre-screen did not prune it), the
analysis found no hard failure, and the fit score is
positive. Everything else has already been vetoed or
never reached the model.

The ranker persists through `JobMatchRepository`, whose
in-memory implementation is exercised here directly.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.application.matching.ranking import (
    DEFAULT_WEIGHTS,
    JobRanker,
    RankedJob,
    RankingWeights,
)
from app.domain.common.clock import FrozenClock, SeededRandomSource
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, JobId
from app.domain.common.money import Money, SalaryPeriod
from app.domain.job.job import (
    EmploymentType,
    Job,
    RemoteType,
    Seniority,
)
from app.domain.job.salary import SalaryInfo
from app.domain.job.salary_parser import ParsedSalary
from app.domain.job_search.preferences import (
    CompanyFilter,
    CompanyMatchMode,
    RemoteScope,
    SearchPreferences,
)
from app.domain.matching.fit_score import FitScore
from app.domain.matching.ports import JobMatchRecord, JobMatchRepository
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.repositories.in_memory.job_match import (
    InMemoryJobMatchRepository,
)

pytestmark = pytest.mark.unit

CANDIDATE = CandidateId("candidate-1")
NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)


def _salary(amount: str, *, currency: str = "EUR") -> SalaryInfo:
    """A known annual salary in one currency."""
    return SalaryInfo.from_parsed(
        ParsedSalary(
            min=Money.of(Decimal(amount), currency),
            max=Money.of(Decimal(amount), currency),
            currency=currency,
            period=SalaryPeriod.YEAR,
            raw_text=f"{amount} {currency} per year",
        )
    )


def _job(**overrides: Any) -> Job:
    """A posting the candidate is a strong match for."""
    fields: dict[str, Any] = {
        "id": JobId("job-1"),
        "source": "test",
        "source_job_id": "ext-1",
        "title": "Backend Engineer",
        "company": "Acme",
        "company_normalized": "acme",
        "description": "Build Python services.",
        "requirements": ("Python required",),
        "skills": ("python",),
        "location": ("Berlin",),
        "salary": _salary("90000"),
        "posted_at": NOW,
        "easy_apply": True,
        "seniority": Seniority.MID,
        "remote_type": RemoteType.HYBRID,
        "employment_type": EmploymentType.FULL_TIME,
        "fingerprint": "fp-1",
    }
    fields.update(overrides)
    return Job(**fields)


def _mismatch_job(**overrides: Any) -> Job:
    """A posting that matches the fit but nothing else."""
    fields: dict[str, Any] = {
        "id": JobId("job-2"),
        "source": "test",
        "source_job_id": "ext-2",
        "title": "Data Scientist",
        "company": "Other Corp",
        "company_normalized": "other corp",
        "description": "Analyze datasets with R.",
        "requirements": ("R required",),
        "skills": ("r",),
        "location": ("Paris",),
        "salary": _salary("50000"),
        "posted_at": NOW - timedelta(days=20),
        "easy_apply": False,
        "seniority": Seniority.SENIOR,
        "remote_type": RemoteType.ONSITE,
        "employment_type": EmploymentType.FULL_TIME,
        "fingerprint": "fp-2",
    }
    fields.update(overrides)
    return Job(**fields)


def _fit(**overrides: Any) -> FitScore:
    """A healthy fit analysis."""
    fields: dict[str, Any] = {
        "fit_score": 72,
        "confidence": 0.8,
        "strengths": ("Python experience",),
        "gaps": (),
        "hard_failures": (),
        "required_match": 0.75,
        "preferred_match": 0.5,
        "explanations": (),
        "evidence_fact_ids": (),
    }
    fields.update(overrides)
    return FitScore(**fields)


def _preferences(**overrides: Any) -> SearchPreferences:
    """Preferences the perfect-match job satisfies exactly."""
    fields: dict[str, Any] = {
        "included_roles": ("backend",),
        "seniority_levels": (Seniority.MID,),
        "locations": ("Berlin",),
        "remote_scope": RemoteScope.SITE_ONLY,
        "technologies": ("python",),
        "salary_floors": {("EUR", SalaryPeriod.YEAR.value): 80000},
        "preferred_companies": CompanyFilter(
            names=("acme",), mode=CompanyMatchMode.SUBSTRING
        ),
        "max_age_days": 14,
    }
    fields.update(overrides)
    return SearchPreferences(**fields)


def _ranker(
    *,
    store: JobMatchRepository | None = None,
    exploration: float = 0.0,
    seed: int = 0,
) -> JobRanker:
    return JobRanker(
        clock=FrozenClock(NOW),
        random_source=SeededRandomSource(seed),
        candidate_id=CANDIDATE,
        job_match_store=store,
        exploration=exploration,
    )


# ---------------------------------------------------------------------------
# The weighted score
# ---------------------------------------------------------------------------


async def test_a_perfect_match_scores_the_weighted_sum() -> None:
    """Every component at 1.0 except the two fit components."""
    ranker = _ranker()
    job = _job()

    ranked = await ranker.rank(
        jobs=[job], fits={job.id: _fit()}, preferences=_preferences()
    )

    assert len(ranked) == 1
    # 0.35*0.72 + 0.20*0.75 + 0.10 + 0.05 + 0.10 + 0.05
    # + 0.05 + 0.05 + 0.05
    assert ranked[0].weighted_score == pytest.approx(0.952)


async def test_a_mismatch_scores_only_the_fit_components() -> None:
    """The same fit, but every preference component is 0."""
    ranker = _ranker()
    job = _mismatch_job()

    ranked = await ranker.rank(
        jobs=[job], fits={job.id: _fit()}, preferences=_preferences()
    )

    # 0.35*0.72 + 0.20*0.75, and nothing else.
    assert ranked[0].weighted_score == pytest.approx(0.402)


async def test_the_weights_sum_to_one() -> None:
    weights = DEFAULT_WEIGHTS
    total = (
        weights.semantic_fit
        + weights.required_skills
        + weights.role_family
        + weights.seniority
        + weights.salary
        + weights.location
        + weights.freshness
        + weights.simplicity
        + weights.preferences
    )
    assert total == pytest.approx(1.0)


async def test_custom_weights_are_honoured() -> None:
    ranker = JobRanker(
        clock=FrozenClock(NOW),
        random_source=SeededRandomSource(0),
        candidate_id=CANDIDATE,
        weights=RankingWeights(
            semantic_fit=1.0,
            required_skills=0.0,
            role_family=0.0,
            seniority=0.0,
            salary=0.0,
            location=0.0,
            freshness=0.0,
            simplicity=0.0,
            preferences=0.0,
        ),
    )
    job = _job()

    ranked = await ranker.rank(
        jobs=[job], fits={job.id: _fit()}, preferences=_preferences()
    )

    assert ranked[0].weighted_score == pytest.approx(0.72)


# ---------------------------------------------------------------------------
# Reasons
# ---------------------------------------------------------------------------


async def test_every_ranked_job_carries_human_readable_reasons() -> None:
    ranker = _ranker()
    job = _job()

    ranked = await ranker.rank(
        jobs=[job], fits={job.id: _fit()}, preferences=_preferences()
    )

    reasons = ranked[0].reasons
    assert reasons
    assert any("fit score 72/100" in reason for reason in reasons)
    assert any("Python experience" in reason for reason in reasons)
    assert any("required skills" in reason for reason in reasons)
    assert any("target roles" in reason for reason in reasons)
    assert any("seniority" in reason for reason in reasons)
    assert any("salary meets your minimum" in reason for reason in reasons)
    assert any("preferred locations" in reason for reason in reasons)
    assert any("posted" in reason for reason in reasons)
    assert any("one-click apply" in reason for reason in reasons)
    assert any("company you follow" in reason for reason in reasons)


async def test_a_mismatch_explains_its_weaknesses() -> None:
    ranker = _ranker()
    job = _mismatch_job()

    ranked = await ranker.rank(
        jobs=[job], fits={job.id: _fit()}, preferences=_preferences()
    )

    reasons = ranked[0].reasons
    assert any("outside your target roles" in reason for reason in reasons)
    assert any("salary below your minimum" in reason for reason in reasons)
    assert any("outside your preferred locations" in reason for reason in reasons)
    assert any("past your 14-day window" in reason for reason in reasons)
    assert any("manual application" in reason for reason in reasons)


async def test_strengths_and_gaps_are_surfaced() -> None:
    ranker = _ranker()
    job = _job()
    fit = _fit(
        strengths=("Python experience", "FastAPI services"),
        gaps=("Kubernetes",),
    )

    ranked = await ranker.rank(
        jobs=[job], fits={job.id: fit}, preferences=_preferences()
    )

    reasons = ranked[0].reasons
    assert any(
        "your experience matches: Python experience, FastAPI services" in reason
        for reason in reasons
    )
    assert any("gaps to close: Kubernetes" in reason for reason in reasons)


# ---------------------------------------------------------------------------
# Ordering and determinism
# ---------------------------------------------------------------------------


async def test_ranking_orders_by_weighted_score() -> None:
    ranker = _ranker()
    perfect = _job()
    mismatch = _mismatch_job()
    fits = {perfect.id: _fit(), mismatch.id: _fit()}

    ranked = await ranker.rank(
        jobs=[mismatch, perfect], fits=fits, preferences=_preferences()
    )

    assert [entry.job.id for entry in ranked] == [perfect.id, mismatch.id]


async def test_ties_break_by_posted_at_newest_first() -> None:
    ranker = _ranker()
    older = _job(
        id=JobId("job-a"),
        fingerprint="fp-a",
        posted_at=NOW - timedelta(days=2),
    )
    newer = _job(
        id=JobId("job-b"),
        fingerprint="fp-b",
        posted_at=NOW - timedelta(days=1),
    )
    fits = {older.id: _fit(), newer.id: _fit()}

    ranked = await ranker.rank(
        jobs=[older, newer], fits=fits, preferences=_preferences()
    )

    # Identical scores: the newer posting ranks first.
    assert [entry.job.id for entry in ranked] == [newer.id, older.id]


async def test_equal_scores_and_dates_break_by_fingerprint() -> None:
    ranker = _ranker()
    left = _job(id=JobId("job-a"), fingerprint="fp-a", posted_at=NOW)
    right = _job(id=JobId("job-b"), fingerprint="fp-b", posted_at=NOW)
    fits = {left.id: _fit(), right.id: _fit()}

    ranked = await ranker.rank(
        jobs=[right, left], fits=fits, preferences=_preferences()
    )

    # Identical scores and dates: the smaller fingerprint first.
    assert [entry.job.id for entry in ranked] == [left.id, right.id]


async def test_undated_postings_sort_after_dated_ones() -> None:
    ranker = _ranker()
    dated = _job(id=JobId("job-a"), fingerprint="fp-a", posted_at=NOW)
    undated = _job(id=JobId("job-b"), fingerprint="fp-b", posted_at=None)
    fits = {dated.id: _fit(), undated.id: _fit()}

    ranked = await ranker.rank(
        jobs=[undated, dated], fits=fits, preferences=_preferences()
    )

    assert [entry.job.id for entry in ranked] == [dated.id, undated.id]


async def test_ranking_is_deterministic_across_runs() -> None:
    jobs = [_job(), _mismatch_job()]
    fits = {job.id: _fit() for job in jobs}
    preferences = _preferences()

    first = await _ranker().rank(jobs=jobs, fits=fits, preferences=preferences)
    second = await _ranker().rank(jobs=jobs, fits=fits, preferences=preferences)

    assert [entry.job.id for entry in first] == [entry.job.id for entry in second]
    assert [entry.weighted_score for entry in first] == [
        entry.weighted_score for entry in second
    ]


async def test_exploration_is_reproducible_with_a_seed() -> None:
    """A seeded exploration nudge is reproducible, not random."""
    jobs = [_job(), _mismatch_job()]
    fits = {job.id: _fit() for job in jobs}
    preferences = _preferences()

    first = await _ranker(exploration=0.1).rank(
        jobs=jobs, fits=fits, preferences=preferences
    )
    second = await _ranker(exploration=0.1).rank(
        jobs=jobs, fits=fits, preferences=preferences
    )

    assert [entry.job.id for entry in first] == [entry.job.id for entry in second]


async def test_negative_exploration_is_rejected() -> None:
    with pytest.raises(PermanentError):
        JobRanker(
            clock=FrozenClock(NOW),
            random_source=SeededRandomSource(0),
            candidate_id=CANDIDATE,
            exploration=-0.1,
        )


# ---------------------------------------------------------------------------
# Rankability
# ---------------------------------------------------------------------------


async def test_hard_failed_postings_are_excluded() -> None:
    ranker = _ranker()
    job = _job()
    fit = _fit(hard_failures=("missing required technology: python",))

    ranked = await ranker.rank(
        jobs=[job], fits={job.id: fit}, preferences=_preferences()
    )

    assert ranked == []


async def test_pruned_postings_are_excluded() -> None:
    """Confidence 0.0 means the pre-screen pruned it: no analysis."""
    ranker = _ranker()
    job = _job()
    fit = _fit(fit_score=0, confidence=0.0)

    ranked = await ranker.rank(
        jobs=[job], fits={job.id: fit}, preferences=_preferences()
    )

    assert ranked == []


async def test_zero_fit_postings_are_excluded() -> None:
    ranker = _ranker()
    job = _job()
    fit = _fit(fit_score=0, confidence=0.9)

    ranked = await ranker.rank(
        jobs=[job], fits={job.id: fit}, preferences=_preferences()
    )

    assert ranked == []


async def test_jobs_without_an_analysis_are_skipped() -> None:
    ranker = _ranker()
    job = _job()

    ranked = await ranker.rank(jobs=[job], fits={}, preferences=_preferences())

    assert ranked == []


# ---------------------------------------------------------------------------
# Component behaviour
# ---------------------------------------------------------------------------


async def test_salary_range_straddling_the_floor_scores_half() -> None:
    ranker = _ranker()
    # A 70000-90000 range straddles the 80000 floor.
    job = _job(salary=_salary("70000"))
    job = Job(
        **{
            **{
                "id": job.id,
                "source": job.source,
                "source_job_id": job.source_job_id,
                "title": job.title,
                "company": job.company,
                "company_normalized": job.company_normalized,
                "description": job.description,
                "requirements": job.requirements,
                "preferred_requirements": job.preferred_requirements,
                "skills": job.skills,
                "location": job.location,
                "salary": SalaryInfo.from_parsed(
                    ParsedSalary(
                        min=Money.of(Decimal("70000"), "EUR"),
                        max=Money.of(Decimal("90000"), "EUR"),
                        currency="EUR",
                        period=SalaryPeriod.YEAR,
                        raw_text="70000-90000 EUR per year",
                    )
                ),
                "posted_at": job.posted_at,
                "easy_apply": job.easy_apply,
                "seniority": job.seniority,
                "remote_type": job.remote_type,
                "employment_type": job.employment_type,
                "fingerprint": job.fingerprint,
            }
        }
    )

    ranked = await ranker.rank(
        jobs=[job], fits={job.id: _fit()}, preferences=_preferences()
    )

    # The salary component is 0.5 instead of 1.0: 0.952 - 0.10*0.5.
    assert ranked[0].weighted_score == pytest.approx(0.902)


async def test_an_undisclosed_salary_scores_zero() -> None:
    ranker = _ranker()
    job = _job(salary=SalaryInfo())

    ranked = await ranker.rank(
        jobs=[job], fits={job.id: _fit()}, preferences=_preferences()
    )

    # The salary component is 0.0 instead of 1.0: 0.952 - 0.10.
    assert ranked[0].weighted_score == pytest.approx(0.852)


async def test_a_remote_posting_matches_any_location_preference() -> None:
    ranker = _ranker()
    job = _job(
        remote_type=RemoteType.REMOTE,
        location=("Remote",),
    )

    ranked = await ranker.rank(
        jobs=[job], fits={job.id: _fit()}, preferences=_preferences()
    )

    assert any("remote work" in reason for reason in ranked[0].reasons)


async def test_an_on_site_posting_outside_the_locations_scores_zero() -> None:
    """A stated location the posting does not match is a 0.0 location."""
    ranker = _ranker()
    job = _job(remote_type=RemoteType.ONSITE, location=("Paris",))

    ranked = await ranker.rank(
        jobs=[job], fits={job.id: _fit()}, preferences=_preferences()
    )

    # Only the location component is lost: 0.952 - 0.05.
    assert ranked[0].weighted_score == pytest.approx(0.952 - 0.05)


async def test_a_remote_posting_suits_any_stated_location() -> None:
    """A remote posting is not rejected for being in the wrong city."""
    ranker = _ranker()
    job = _job(remote_type=RemoteType.REMOTE, location=("Remote",))

    ranked = await ranker.rank(
        jobs=[job], fits={job.id: _fit()}, preferences=_preferences()
    )

    assert ranked[0].weighted_score == pytest.approx(0.952)


async def test_freshness_decays_over_the_window() -> None:
    ranker = _ranker()
    # 7 days into a 14-day window: freshness is 1 - 7/14 = 0.5.
    job = _job(posted_at=NOW - timedelta(days=7))

    ranked = await ranker.rank(
        jobs=[job], fits={job.id: _fit()}, preferences=_preferences()
    )

    # The freshness component is 0.5 instead of 1.0: 0.952 - 0.05*0.5.
    assert ranked[0].weighted_score == pytest.approx(0.952 - 0.025)


async def test_no_preferences_stated_leaves_neutral_components() -> None:
    """With no preferences, the preference components are neutral (0.5)."""
    ranker = _ranker()
    job = _job()
    preferences = SearchPreferences()

    ranked = await ranker.rank(
        jobs=[job], fits={job.id: _fit()}, preferences=preferences
    )

    # semantic 0.35*0.72 + required 0.20*0.75
    # + role 0.10*0.5 + seniority 0.05*0.5 + salary 0.10*0.5
    # + location 0.05*0.5 + freshness 0.05*1.0 + simplicity 0.05*1.0
    # + preferences 0.05*0.5
    assert ranked[0].weighted_score == pytest.approx(
        0.252 + 0.15 + 0.05 + 0.025 + 0.05 + 0.025 + 0.05 + 0.05 + 0.025
    )


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------


async def test_ranking_persists_job_match_records() -> None:
    session = MemorySession()
    store = InMemoryJobMatchRepository(session)
    ranker = _ranker(store=store)
    job = _job()

    ranked = await ranker.rank(
        jobs=[job], fits={job.id: _fit()}, preferences=_preferences()
    )
    await session.commit()

    assert isinstance(ranked[0], RankedJob)
    record = await store.get(job_id=job.id)
    assert record is not None
    assert record.candidate_id == CANDIDATE
    assert record.job_id == job.id
    assert record.score == 72
    assert record.weighted_score == pytest.approx(0.952)
    # The FitScore fields with no column of their own travel in
    # the components JSONB, its designed purpose.
    assert record.components["hard_failures"] == []
    assert record.components["required_match"] == 0.75
    assert record.components["preferred_match"] == 0.5
    assert record.components["reasons"]
    assert record.strengths == ("Python experience",)
    assert record.gaps == ()
    assert record.scored_at == NOW


async def test_persistence_is_upsert_by_job_id() -> None:
    session = MemorySession()
    store = InMemoryJobMatchRepository(session)
    ranker = _ranker(store=store)
    job = _job()

    await ranker.rank(
        jobs=[job], fits={job.id: _fit(fit_score=50)}, preferences=_preferences()
    )
    await session.commit()
    # A second run of the same posting replaces the first analysis.
    await ranker.rank(
        jobs=[job], fits={job.id: _fit(fit_score=80)}, preferences=_preferences()
    )
    await session.commit()

    records = await store.list_for_candidate(candidate_id=CANDIDATE)
    assert len(records) == 1
    assert records[0].score == 80


async def test_records_are_listed_highest_score_first() -> None:
    session = MemorySession()
    store = InMemoryJobMatchRepository(session)
    ranker = _ranker(store=store)
    perfect = _job()
    mismatch = _mismatch_job()
    fits = {perfect.id: _fit(), mismatch.id: _fit()}

    await ranker.rank(jobs=[perfect, mismatch], fits=fits, preferences=_preferences())
    await session.commit()

    records = await store.list_for_candidate(candidate_id=CANDIDATE)
    assert [record.job_id for record in records] == [perfect.id, mismatch.id]
    assert records[0].weighted_score > records[1].weighted_score


# ---------------------------------------------------------------------------
# The in-memory store
# ---------------------------------------------------------------------------


async def test_the_store_upserts_by_job_id() -> None:
    session = MemorySession()
    store = InMemoryJobMatchRepository(session)
    first = JobMatchRecord(
        candidate_id=CANDIDATE,
        job_id=JobId("job-1"),
        score=50,
        weighted_score=0.5,
    )
    second = JobMatchRecord(
        candidate_id=CANDIDATE,
        job_id=JobId("job-1"),
        score=80,
        weighted_score=0.8,
    )

    await store.upsert(first)
    await session.commit()
    await store.upsert(second)
    await session.commit()

    records = await store.list_for_candidate(candidate_id=CANDIDATE)
    assert len(records) == 1
    assert records[0].score == 80
    assert records[0].weighted_score == 0.8


async def test_the_store_returns_none_for_an_unknown_job() -> None:
    store = InMemoryJobMatchRepository(MemorySession())

    record = await store.get(job_id=JobId("missing"))

    assert record is None


async def test_the_store_respects_the_listing_limit() -> None:
    session = MemorySession()
    store = InMemoryJobMatchRepository(session)
    for index in range(5):
        await store.upsert(
            JobMatchRecord(
                candidate_id=CANDIDATE,
                job_id=JobId(f"job-{index}"),
                score=index,
                weighted_score=index / 10,
            )
        )
    await session.commit()

    records = await store.list_for_candidate(candidate_id=CANDIDATE, limit=3)

    assert len(records) == 3
    # Highest weighted score first.
    assert [record.weighted_score for record in records] == [0.4, 0.3, 0.2]
