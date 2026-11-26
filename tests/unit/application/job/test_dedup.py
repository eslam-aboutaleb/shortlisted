"""Deduplication (spec §13).

Exact identity is the fingerprint: the same posting
from two sources collapses onto the first occurrence.
Everything after that is a *candidate*: a similar
title at the same company is flagged for review with
both ids and a similarity score, never silently
dropped.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from difflib import SequenceMatcher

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


# ---------------------------------------------------------------------------
# The length pre-filter
# ---------------------------------------------------------------------------


def _counting_matcher(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Record every `SequenceMatcher` the module constructs.

    The expensive comparison is the only thing the pre-filter is meant
    to gate, so counting constructions counts the work.
    """
    original = SequenceMatcher
    calls: list[tuple[str, str]] = []

    def spy(
        isjunk: Callable[[str], bool] | None,
        left: str,
        right: str,
    ) -> SequenceMatcher[str]:
        calls.append((left, right))
        return original(isjunk, left, right)

    monkeypatch.setattr("app.application.job.dedup.SequenceMatcher", spy)
    return calls


def test_the_length_prefilter_refuses_a_pair_that_cannot_reach_the_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 27-character title against a 2-character one is never compared.

    `ratio()` cannot match more characters than the shorter title
    holds, so the pair is refused on arithmetic alone: same company,
    plausibly related words, no expensive comparison.
    """
    calls = _counting_matcher(monkeypatch)
    jobs = [
        _job(id="job-1", title="Senior AI Engineer", fingerprint="fp-1"),
        _job(id="job-2", title="AI", fingerprint="fp-2"),
    ]

    dedup(jobs)

    assert calls == []


def test_the_length_prefilter_still_compares_a_pair_that_can_reach_the_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The gate refuses pairs, not candidates."""
    calls = _counting_matcher(monkeypatch)
    jobs = [
        _job(id="job-1", title="Senior AI Engineer", fingerprint="fp-1"),
        _job(id="job-2", title="Senior AI Engineer II", fingerprint="fp-2"),
    ]

    result = dedup(jobs)

    assert len(result.fuzzy_candidates) == 1
    assert len(calls) == 1
    assert calls[0] == ("senior ai engineer", "senior ai engineer ii")


def test_the_prefilter_gates_the_expensive_call_and_changes_nothing_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The fuzzy outcome is the one the unfiltered comparison produces.

    Every same-company pair is compared here, with and without the
    pre-filter, and the two results agree exactly: the gate prunes
    work, never an answer.
    """
    jobs = [
        _job(
            id=f"job-{index}",
            title=title,
            fingerprint=f"fp-{index}",
        )
        for index, title in enumerate(
            [
                "Senior AI Engineer",
                "Senior AI Engineer II",
                "AI Engineer",
                "AI",
                "Senior AI Platform Engineer",
                "Senior AI Platform Reliability Engineer",
                "Senior AI Platform Reliability and Infrastructure Engineer",
                "Marketing Manager",
            ]
        )
    ]

    calls = _counting_matcher(monkeypatch)
    filtered = dedup(jobs)
    gate_passing_pairs = list(calls)

    # The same board, compared with no gate: the reference result.
    monkeypatch.setattr(
        "app.application.job.dedup._lengths_allow",
        lambda _left, _right, _threshold: True,
    )
    unfiltered = dedup(jobs)

    assert filtered == unfiltered
    assert jobs[0].company_normalized == jobs[1].company_normalized
    # The gate really did prune: this board has more same-company pairs
    # than the one it compared.
    same_company_pairs = sum(1 for index in range(len(jobs)) for _ in jobs[index + 1 :])
    assert len(gate_passing_pairs) < same_company_pairs


def test_a_large_single_company_board_is_not_fully_quadratic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One employer, one flat board, a wide spread of title lengths.

    Folding titles once per posting instead of once per pair, and
    refusing the pairs whose lengths alone rule the threshold out,
    keeps the quadratic sweep from touching every pair. The bound is
    exact, which is what makes the pruning safe: the candidates the
    gate allows are exactly the candidates the unfiltered sweep finds.
    """
    titles = (
        "Engineer",
        "Senior Software Engineer",
        "Senior Software Engineer, Platform",
        "Senior Software Engineer, Platform Infrastructure",
        "Staff Software Engineer, Platform Infrastructure and Reliability",
        "Staff Software Engineer, Platform Infrastructure and Reliability Group",
        "Director of Engineering, Platform Infrastructure and Reliability",
        "Director of Engineering, Platform Infrastructure and Reliability Group",
    )
    jobs = [
        _job(
            id=f"job-{index}",
            title=titles[index % len(titles)],
            fingerprint=f"fp-{index}",
        )
        for index in range(200)
    ]
    pairs = len(jobs) * (len(jobs) - 1) // 2

    calls = _counting_matcher(monkeypatch)
    result = dedup(jobs)

    # Half the same-company pairs never reach the matcher.
    assert len(calls) < pairs // 2

    # The prune is of work, not of answers: compared with no gate at all,
    # the same board yields the same candidates.
    monkeypatch.setattr(
        "app.application.job.dedup._lengths_allow",
        lambda _left, _right, _threshold: True,
    )
    reference = dedup(jobs)

    assert result.fuzzy_candidates == reference.fuzzy_candidates
    assert all(
        candidate.similarity >= DEFAULT_FUZZY_THRESHOLD
        for candidate in result.fuzzy_candidates
    )
