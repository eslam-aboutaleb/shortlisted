"""LLM-free job screen: cheap, explainable, and never a fit claim."""

from __future__ import annotations

from dataclasses import replace

import pytest
from tests.unit.application.resume.test_rating import _CV, _RESUME, _job, _seed

from app.application.capabilities.screening import screen_job, screen_jobs
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId

pytestmark = pytest.mark.unit

_CANDIDATE = CandidateId("local-candidate")


def _with_skills(skills: tuple[str, ...], company: str = "Example"):
    return replace(_job(requirements=()), skills=skills, company=company)


def test_a_posting_the_cv_covers_is_kept_with_matched_and_missing_skills() -> None:
    job = _with_skills(("python", "fastapi", "gcp", "kubernetes"))
    result = screen_job(job, _CV, excluded_companies=(), min_coverage=0.3)
    assert result.decision == "keep"
    assert result.matched == ("python", "fastapi", "gcp")
    assert result.missing == ("kubernetes",)
    assert result.coverage == 0.75


def test_a_posting_the_cv_barely_mentions_is_dropped_with_the_numbers() -> None:
    job = _with_skills((".net", "c#", "azure", "sql server"))
    result = screen_job(job, _CV, excluded_companies=(), min_coverage=0.3)
    assert result.decision == "drop"
    assert "0 of 4" in result.reasons[0]


def test_skills_match_on_word_boundaries() -> None:
    job = _with_skills(("java", "go", "sql"))
    result = screen_job(
        job, "I know JavaScript, Django and PostgreSQL.", excluded_companies=(), min_coverage=0.3
    )
    assert result.matched == ()


def test_an_excluded_company_is_dropped_whatever_the_overlap() -> None:
    job = _with_skills(("python", "fastapi", "gcp"), company="Vodafone Egypt")
    result = screen_job(job, _CV, excluded_companies=("vodafone",), min_coverage=0.3)
    assert result.decision == "drop"
    assert "excluded" in result.reasons[0]


def test_too_few_keywords_never_drop() -> None:
    job = _with_skills(("kubernetes", "terraform"))
    result = screen_job(job, _CV, excluded_companies=(), min_coverage=0.9)
    assert result.decision == "keep" or result.decision == "needs_judgement"
    assert result.decision != "drop"


def test_a_posting_with_no_short_skills_needs_judgement_not_a_drop() -> None:
    job = replace(
        _job(requirements=("Ten years of building distributed systems at scale in production",)),
        skills=(),
    )
    result = screen_job(job, _CV, excluded_companies=(), min_coverage=0.3)
    assert result.decision == "needs_judgement"
    assert result.coverage is None


async def test_screen_jobs_ranks_survivors_and_reports_unknown_ids() -> None:
    good = _with_skills(("python", "fastapi", "gcp"))
    bad = _with_skills((".net", "c#", "azure"))
    async with _seed(good) as uow:
        await uow.repositories.jobs.add(bad)
        await uow.commit()
        out = await screen_jobs(
            uow=uow,
            candidate_id=_CANDIDATE,
            resume_id=_RESUME,
            job_ids=[str(bad.id), str(good.id), "missing-id"],
        )
    assert [r["decision"] for r in out["results"]] == ["keep", "drop"]
    assert out["survivors"] == [str(good.id)]
    assert out["not_found"] == ["missing-id"]
    assert out["method"] == "keyword_overlap"
    assert _CV not in str(out)


async def test_bad_arguments_are_refused() -> None:
    job = _with_skills(("python",))
    async with _seed(job) as uow:
        for kwargs in ({"job_ids": []}, {"job_ids": [str(job.id)], "min_coverage": 2.0}):
            with pytest.raises(PermanentError):
                await screen_jobs(
                    uow=uow,
                    candidate_id=_CANDIDATE,
                    resume_id=_RESUME,
                    **{"job_ids": [], **kwargs},
                )


def _with_text(text: str):
    return replace(_with_skills(("python", "fastapi", "gcp")), description_text=text)


def test_a_citizenship_requirement_drops_the_job_with_the_quote() -> None:
    job = _with_text("You must be a US citizen. Build APIs.")
    result = screen_job(job, _CV, excluded_companies=(), min_coverage=0.3)
    assert result.decision == "drop"
    assert "citizenship or residency is required" in result.reasons[0]
    assert "You must be a US citizen." in result.reasons[0]


def test_a_required_language_the_cv_lacks_drops_the_job() -> None:
    job = _with_text("Fluent German is required for daily work.")
    result = screen_job(job, _CV, excluded_companies=(), min_coverage=0.3)
    assert result.decision == "drop"
    assert result.reasons[0].startswith("language fail:")


def test_right_to_work_wording_asks_for_judgement_instead_of_dropping() -> None:
    job = _with_text("You need the right to work in the UK.")
    result = screen_job(job, _CV, excluded_companies=(), min_coverage=0.3)
    assert result.decision == "needs_judgement"
    assert any(reason.startswith("eligibility flag:") for reason in result.reasons)
    assert result.coverage == 1.0


def test_a_clean_posting_is_unchanged_by_the_gates() -> None:
    job = _with_text("Remote worldwide. Build Python APIs.")
    result = screen_job(job, _CV, excluded_companies=(), min_coverage=0.3)
    assert result.decision == "keep"
    assert len(result.reasons) == 1
