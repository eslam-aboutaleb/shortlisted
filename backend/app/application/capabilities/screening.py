"""LLM-free screen of saved jobs against the candidate's stored CV.

A cheap agent should not spend a model call on a posting that cannot fit.
This reads the CV and each job on the server, drops excluded companies and
postings whose stated skills the CV barely mentions, and ranks the rest. It is
keyword overlap, not fit: it says "worth a closer look" or "drop", and the
caller still rates the survivors (see `get_rating_task`). The CV text never
leaves the server.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Final

from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, JobId, ResumeId
from app.domain.job.posting_gates import FAIL, posting_findings
from app.domain.ports import JobRecord, UnitOfWork

MAX_JOBS: Final[int] = 50
DEFAULT_MIN_COVERAGE: Final[float] = 0.3
#: With fewer stated keywords than this, overlap says too little to drop on.
MIN_KEYWORDS_TO_DROP: Final[int] = 3
#: A requirement sentence is only a keyword when it is short, like a skill.
_MAX_KEYWORD_WORDS: Final[int] = 4


@dataclass(frozen=True, slots=True)
class ScreenedJob:
    job_id: str
    title: str
    company: str
    decision: str
    reasons: tuple[str, ...]
    coverage: float | None
    matched: tuple[str, ...]
    missing: tuple[str, ...]

    def view(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "title": self.title[:300],
            "company": self.company[:200],
            "decision": self.decision,
            "reasons": list(self.reasons),
            "keyword_coverage": None if self.coverage is None else round(self.coverage, 2),
            "matched_keywords": list(self.matched[:30]),
            "missing_keywords": list(self.missing[:30]),
        }


def _normalise(value: str) -> str:
    return re.sub(r"\s+", " ", value.casefold()).strip()


def _keywords(job: JobRecord) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    candidates = list(job.skills) + [
        text
        for text in (*job.requirements, *job.preferred_requirements)
        if 0 < len(text.split()) <= _MAX_KEYWORD_WORDS
    ]
    for raw in candidates:
        key = _normalise(raw)
        if key and key not in seen:
            seen.add(key)
            out.append(raw.strip())
    return out


def keyword_split(job: JobRecord, cv_text: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The posting's short skills the CV names, and the ones it does not."""
    haystack = _normalise(cv_text)
    keywords = _keywords(job)
    matched = tuple(k for k in keywords if _contains(haystack, k))
    return matched, tuple(k for k in keywords if k not in matched)


def _contains(haystack: str, needle: str) -> bool:
    key = _normalise(needle)
    return bool(key) and re.search(rf"(?<!\w){re.escape(key)}(?!\w)", haystack) is not None


def excluded_company_name(company: str, names: Iterable[str]) -> str | None:
    """The excluded name a company matches (case and spacing aside), if any."""
    haystack = _normalise(company)
    for name in names:
        if _normalise(name) and _normalise(name) in haystack:
            return name
    return None


def screen_job(
    job: JobRecord,
    cv_text: str,
    *,
    excluded_companies: tuple[str, ...],
    min_coverage: float,
) -> ScreenedJob:
    haystack = _normalise(cv_text)
    for name in excluded_companies:
        if excluded_company_name(job.company, (name,)):
            return ScreenedJob(
                str(job.id),
                job.title,
                job.company,
                "drop",
                (f"company matches an excluded name: {name}",),
                None,
                (),
                (),
            )
    gates = posting_findings(job.description_text or "", cv_text)
    failed = [f for f in gates if f.verdict == FAIL]
    if failed:
        return ScreenedJob(
            str(job.id),
            job.title,
            job.company,
            "drop",
            tuple(f.reason() for f in failed[:3]),
            None,
            (),
            (),
        )
    flagged = tuple(f.reason() for f in gates[:3])
    keywords = _keywords(job)
    if not keywords:
        return ScreenedJob(
            str(job.id),
            job.title,
            job.company,
            "needs_judgement",
            ("the posting lists no short skills or requirements to compare", *flagged),
            None,
            (),
            (),
        )
    matched = tuple(k for k in keywords if _contains(haystack, k))
    missing = tuple(k for k in keywords if k not in matched)
    coverage = len(matched) / len(keywords)
    if len(keywords) >= MIN_KEYWORDS_TO_DROP and coverage < min_coverage:
        decision = "drop"
        reason = f"CV mentions only {len(matched)} of {len(keywords)} stated skills"
    else:
        decision = "keep"
        reason = f"CV mentions {len(matched)} of {len(keywords)} stated skills"
    if flagged and decision == "keep":
        decision = "needs_judgement"
    return ScreenedJob(
        str(job.id),
        job.title,
        job.company,
        decision,
        (reason, *flagged),
        coverage,
        matched,
        missing,
    )


async def screen_jobs(
    *,
    uow: UnitOfWork,
    candidate_id: CandidateId,
    resume_id: ResumeId,
    job_ids: list[str],
    extra_excluded_companies: list[str] | None = None,
    min_coverage: float = DEFAULT_MIN_COVERAGE,
) -> dict[str, Any]:
    if not job_ids or len(job_ids) > MAX_JOBS:
        raise PermanentError(f"send between 1 and {MAX_JOBS} job ids")
    if not 0.0 <= min_coverage <= 1.0:
        raise PermanentError("min_coverage must be between 0 and 1")
    resume = await uow.repositories.resumes.get(resume_id, candidate_id=candidate_id)
    if resume is None:
        raise PermanentError("the selected resume was not found")
    if resume.is_scanned or not resume.text.strip():
        raise PermanentError("this resume has no usable text layer to screen against")
    stored = await uow.repositories.settings.get(candidate_id)
    preference_names: tuple[str, ...] = stored[0].excluded_companies.names if stored else ()
    excluded = (*preference_names, *(extra_excluded_companies or []))
    screened: list[ScreenedJob] = []
    unknown: list[str] = []
    for raw in dict.fromkeys(job_ids):
        job = await uow.repositories.jobs.get(JobId(raw), candidate_id=candidate_id)
        if job is None:
            unknown.append(raw)
            continue
        screened.append(
            screen_job(job, resume.text, excluded_companies=excluded, min_coverage=min_coverage)
        )
    order = {"keep": 0, "needs_judgement": 1, "drop": 2}
    screened.sort(key=lambda s: (order[s.decision], -(s.coverage or 0.0)))
    survivors = [s.job_id for s in screened if s.decision != "drop"]
    return {
        "method": "keyword_overlap",
        "note": (
            "Keyword overlap is a cheap filter, not a fit score. A drop means the stored CV "
            "barely mentions the posting's stated skills or the company is excluded."
        ),
        "results": [s.view() for s in screened],
        "not_found": unknown,
        "survivors": survivors,
        "next_step": (
            "Call get_rating_task and submit_rating for each survivor, then verify_job."
            if survivors
            else "Nothing survived the screen. Run another search."
        ),
    }
