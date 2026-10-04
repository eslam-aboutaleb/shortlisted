"""Deduplication (spec §13).

Exact identity is the fingerprint: the same posting
from two sources collapses onto the first occurrence.
Everything after that is a *candidate*: a similar
title at the same company is flagged for review with
both ids and a similarity score, never silently
dropped.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.application.job.dedup import (
    DEFAULT_FUZZY_THRESHOLD,
    DedupResult,
    dedup,
)
from app.domain.common.ids import JobId
from app.domain.common.text_norm import Seniority
from app.domain.job.job import (
    EmploymentType as JobEmploymentType,
)
from app.domain.job.job import (
    Job,
    RemoteType,
)
from app.domain.job.salary import SalaryInfo

pytestmark = pytest.mark.unit

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)


def _job(
    *,
    id: str = "job-1",
    title: str = "Senior AI Engineer",
    company: str = "Acme",
    company_normalized: str = "acme",
    location: str = "Cairo",
    fingerprint: str = "fp-1",
    source: str = "greenhouse",
    source_job_id: str = "ext-1",
    url: str = "https://example.com/jobs/1",
    posted_at: datetime | None = None,
) -> Job:
    return Job(
        id=JobId(id),
        source=source,
        source_job_id=source_job_id,
        title=title,
        company=company,
        company_normalized=company_normalized,
        location=(location,),
        remote_type=RemoteType.ONSITE,
        employment_type=JobEmploymentType.FULL_TIME,
        seniority=Seniority.SENIOR,
        salary=SalaryInfo(),
        description="Build the AI platform.",
        skills=("Python",),
        posted_at=posted_at or NOW - timedelta(days=1),
        job_url=url,
        fingerprint=fingerprint,
    )


# ---------------------------------------------------------------------------
# Exact dedup
# ---------------------------------------------------------------------------


def test_the_same_fingerprint_dedups_to_the_first_occurrence() -> None:
    first = _job(id="job-1", fingerprint="fp-1")
    second = _job(id="job-2", fingerprint="fp-1", source="bayt")
    result = dedup([first, second])
    assert result.unique == (first,)
    assert len(result.exact_duplicates) == 1
    duplicate = result.exact_duplicates[0]
    assert duplicate.kept is first
    assert duplicate.dropped is second
    assert duplicate.fingerprint == "fp-1"


def test_three_jobs_with_one_fingerprint_keep_one_and_drop_two() -> None:
    jobs = [
        _job(id="job-1", fingerprint="fp-1"),
        _job(id="job-2", fingerprint="fp-1"),
        _job(id="job-3", fingerprint="fp-1"),
    ]
    result = dedup(jobs)
    assert result.unique == (jobs[0],)
    assert [d.dropped.id for d in result.exact_duplicates] == [
        JobId("job-2"),
        JobId("job-3"),
    ]


def test_different_fingerprints_never_exact_dedup() -> None:
    first = _job(id="job-1", fingerprint="fp-1")
    second = _job(id="job-2", fingerprint="fp-2")
    result = dedup([first, second])
    assert result.unique == (first, second)
    assert result.exact_duplicates == ()


def test_the_same_company_and_title_with_different_utm_params_dedups() -> None:
    base = "https://example.com/jobs/123"
    first = _job(
        id="job-1",
        fingerprint="fp-utm",
        url=f"{base}?utm_source=linkedin&utm_medium=cpc",
    )
    second = _job(
        id="job-2",
        fingerprint="fp-utm",
        url=f"{base}?utm_campaign=spring&fbclid=abc",
    )
    result = dedup([first, second])
    assert result.unique == (first,)
    assert len(result.exact_duplicates) == 1


def test_empty_input_yields_an_empty_result() -> None:
    result = dedup([])
    assert result == DedupResult((), (), ())


def test_unique_jobs_keep_their_first_seen_order() -> None:
    jobs = [
        _job(id="job-1", fingerprint="fp-1"),
        _job(id="job-2", fingerprint="fp-2"),
        _job(id="job-3", fingerprint="fp-3"),
    ]
    result = dedup(jobs)
    assert result.unique == tuple(jobs)


# ---------------------------------------------------------------------------
# Fuzzy candidates
# ---------------------------------------------------------------------------


def test_a_similar_title_at_the_same_company_is_a_fuzzy_candidate() -> None:
    first = _job(id="job-1", title="Senior AI Engineer", fingerprint="fp-1")
    second = _job(
        id="job-2",
        title="Senior AI Software Engineer",
        fingerprint="fp-2",
    )
    result = dedup([first, second])
    assert result.unique == (first, second)
    assert len(result.fuzzy_candidates) == 1
    candidate = result.fuzzy_candidates[0]
    assert candidate.kept is first
    assert candidate.candidate is second
    assert candidate.similarity >= DEFAULT_FUZZY_THRESHOLD


def test_an_identical_title_at_the_same_company_is_a_candidate() -> None:
    first = _job(id="job-1", title="Backend Engineer", fingerprint="fp-1")
    second = _job(id="job-2", title="Backend Engineer", fingerprint="fp-2")
    result = dedup([first, second])
    assert result.unique == (first, second)
    assert result.fuzzy_candidates[0].similarity == 1.0


def test_fuzzy_matching_ignores_case_and_punctuation() -> None:
    first = _job(id="job-1", title="Senior AI Engineer!", fingerprint="fp-1")
    second = _job(id="job-2", title="senior ai engineer", fingerprint="fp-2")
    result = dedup([first, second])
    assert result.fuzzy_candidates[0].similarity == 1.0


def test_different_companies_never_merge() -> None:
    first = _job(
        id="job-1",
        title="Senior AI Engineer",
        company="Acme",
        company_normalized="acme",
        fingerprint="fp-1",
    )
    second = _job(
        id="job-2",
        title="Senior AI Engineer",
        company="Initech",
        company_normalized="initech",
        fingerprint="fp-2",
    )
    result = dedup([first, second])
    assert result.unique == (first, second)
    assert result.fuzzy_candidates == ()


def test_a_dissimilar_title_is_not_a_candidate() -> None:
    first = _job(id="job-1", title="Senior AI Engineer", fingerprint="fp-1")
    second = _job(id="job-2", title="Marketing Manager", fingerprint="fp-2")
    result = dedup([first, second])
    assert result.fuzzy_candidates == ()


def test_a_title_below_the_threshold_is_not_a_candidate() -> None:
    first = _job(id="job-1", title="Senior AI Engineer", fingerprint="fp-1")
    second = _job(id="job-2", title="AI Engineer", fingerprint="fp-2")
    result = dedup([first, second])
    assert result.fuzzy_candidates == ()


def test_an_empty_title_never_fuzzy_matches() -> None:
    first = _job(id="job-1", title="", fingerprint="fp-1")
    second = _job(id="job-2", title="", fingerprint="fp-2")
    result = dedup([first, second])
    assert result.fuzzy_candidates == ()


def test_a_custom_threshold_widens_the_net() -> None:
    first = _job(id="job-1", title="Senior AI Engineer", fingerprint="fp-1")
    second = _job(id="job-2", title="AI Engineer", fingerprint="fp-2")
    strict = dedup([first, second])
    loose = dedup([first, second], fuzzy_threshold=0.7)
    assert strict.fuzzy_candidates == ()
    assert len(loose.fuzzy_candidates) == 1


def test_exact_duplicates_are_not_fuzzy_candidates() -> None:
    first = _job(id="job-1", title="Senior AI Engineer", fingerprint="fp-1")
    second = _job(id="job-2", title="Senior AI Engineer", fingerprint="fp-1")
    result = dedup([first, second])
    assert result.unique == (first,)
    assert result.fuzzy_candidates == ()


def test_fuzzy_candidates_chain_pairwise() -> None:
    jobs = [
        _job(id="job-1", title="Senior AI Engineer", fingerprint="fp-1"),
        _job(id="job-2", title="Senior AI Software Engineer", fingerprint="fp-2"),
        _job(id="job-3", title="Senior AI Software Engineer II", fingerprint="fp-3"),
    ]
    result = dedup(jobs)
    assert result.unique == tuple(jobs)
    assert len(result.fuzzy_candidates) == 2
    assert result.fuzzy_candidates[0].kept is jobs[0]
    assert result.fuzzy_candidates[0].candidate is jobs[1]
    assert result.fuzzy_candidates[1].kept is jobs[1]
    assert result.fuzzy_candidates[1].candidate is jobs[2]


def test_dedup_is_deterministic() -> None:
    jobs = [
        _job(id="job-1", title="Senior AI Engineer", fingerprint="fp-1"),
        _job(id="job-2", title="Senior AI Software Engineer", fingerprint="fp-2"),
        _job(id="job-3", title="Marketing Manager", fingerprint="fp-3"),
        _job(id="job-4", title="Senior AI Engineer", fingerprint="fp-1"),
    ]
    first = dedup(jobs)
    second = dedup(jobs)
    assert first == second
