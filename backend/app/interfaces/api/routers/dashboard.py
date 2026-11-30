"""Dashboard summary endpoint (spec §39).

The dashboard is the one surface where a plausible number that counts the
wrong rows is worse than no number at all, so two rules shape this
module.

**A card says what it counts.** Every card declares the exact statuses
behind it, in the payload, next to the number. Nothing here relies on a
reader guessing what "needs your input" means, because the honest
definition and the tempting one differ: it is *a human is waiting*, not
*the run failed*. `FAILED` is the agent's to retry and is counted by no
card; `SUBMISSION_UNCERTAIN` means a click happened but the vendor's
confirmation was never verified, so it is neither applied nor invisible -
it needs the candidate. The applications waiting on a person are
therefore partitioned across two disjoint cards: `READY_FOR_REVIEW`
(the review the candidate must approve) on `ready_to_apply`, and
`BLOCKED` (an interrupt only they can clear) on `needs_your_input`.

**A count is a count.** Neither repository on the port has a count
method, so a count is computed by walking the candidate's pages to
exhaustion. The number is exact for any row count; the cost is one round
trip per `COUNT_PAGE_SIZE` rows per status, and peak memory is bounded by
the page size rather than by the total. Nothing here ever reports the
page size as if it were the total.

Recommendations are the genuinely top-ranked postings the candidate has
not acted on, ranked by the stored `weighted_score`. That read is bounded
by `RECOMMENDATION_SCAN` rows: it is a ranked list, not a total, and the
bound is named here rather than left to be discovered. A posting the
candidate has marked not interested is one they have acted on - their
own decision, not the posting's status - so it is skipped here and stays
skipped until they undo it.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.application.matching.host_fit import HOST_MODEL_VERSION
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId
from app.domain.common.pagination import Cursor
from app.domain.common.text_norm import JobStatus
from app.domain.matching.ports import JobMatchRecord
from app.domain.ports import ApplicationStatus, JobRecord
from app.infrastructure.db.models import FitScan as FitScanModel
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.routers.deps import Depends_principal

if TYPE_CHECKING:
    # The repository bag is private to the UoW module, but it is exactly what
    # `Depends(get_uow)` produces, and naming it here is what lets this module
    # be checked against the repositories it calls rather than against `Any`.
    from app.infrastructure.db.uow import _RepositoryBag

router = APIRouter(prefix="/dashboard", tags=["dashboard"])

#: Rows per page while counting. Not a cap on the count - the walk continues
#: until the repository reports no more pages - only the unit of work.
COUNT_PAGE_SIZE: Final = 200

#: The largest number of recommendations a caller may ask for.
MAX_RECOMMENDATIONS: Final = 50

#: How many recommendations a caller gets unless it asks for another number.
DEFAULT_RECOMMENDATIONS: Final = 10

#: How many stored analyses the recommendation read considers. Ranking reads
#: `job_matches` in descending `weighted_score`, so the top of that order is
#: the top-ranked set; a candidate with more analyses than this sees the
#: strongest `RECOMMENDATION_SCAN` of them and nothing below.
RECOMMENDATION_SCAN: Final = 500

#: A posting in one of these statuses is one the candidate has already dealt
#: with, so recommending it again would be noise: shortlisted is the point of
#: a shortlist, applied is done, rejected and expired are dead, and withdrawn
#: was called off on purpose.
ACTED_ON_STATUSES: Final[frozenset[JobStatus]] = frozenset(
    {
        JobStatus.SHORTLISTED,
        JobStatus.APPLIED,
        JobStatus.WITHDRAWN,
        JobStatus.REJECTED,
        JobStatus.EXPIRED,
    }
)

#: The job statuses a posting is a "new match" while it sits in one of them:
#: seen and analysed, not yet shortlisted, not applied to, not filtered out.
NEW_MATCH_STATUSES: Final[tuple[JobStatus, ...]] = (
    JobStatus.DISCOVERED,
    JobStatus.NORMALIZED,
    JobStatus.ENRICHED,
    JobStatus.SCORED,
)

#: The card/status mapping, declared once and published in the response so the
#: numbers can be read without reading this module.
CARD_STATUSES: Final[dict[str, tuple[str, ...]]] = {
    "new_matches": tuple(status.value for status in NEW_MATCH_STATUSES),
    "shortlisted": (JobStatus.SHORTLISTED.value,),
    "ready_to_apply": (ApplicationStatus.READY_FOR_REVIEW.value,),
    "applied": (ApplicationStatus.SUBMITTED.value,),
    "needs_your_input": (
        ApplicationStatus.BLOCKED.value,
        ApplicationStatus.SUBMISSION_UNCERTAIN.value,
        # A dry run stopped exactly where the candidate would decide, so it
        # waits on them the same way a blocked application does: not submittable
        # from here, one retry away from the real run.
        ApplicationStatus.DRY_RUN_COMPLETED.value,
    ),
}


# ---------------------------------------------------------------------------
# Dependencies
# ---------------------------------------------------------------------------


def get_uow() -> SqlAlchemyUnitOfWork:
    """FastAPI dependency: a transaction boundary."""
    return SqlAlchemyUnitOfWork()


Depends_uow = Depends(get_uow)


# ---------------------------------------------------------------------------
# Response models
# ---------------------------------------------------------------------------


class RecommendedJob(BaseModel):
    """One posting the candidate has not acted on yet."""

    job_id: str
    title: str
    company: str
    company_normalized: str
    location: str | None = None
    remote_type: str
    source: str
    url: str
    #: The `FitScore.fit_score` percentage the analysis stored.
    score: int
    #: The ranking's weighted score (spec §68) this list is ordered by.
    weighted_score: float
    strengths: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    #: What judged this posting: `host_agent` for a host verdict, otherwise
    #: the stored model version. It is what keeps a host judgement from being
    #: read as a model fit score.
    evaluated_by: str | None = None


class FitScanState(BaseModel):
    """The candidate's newest explicit fit-scan request.

    Recommendations are a judgement, and a judgement is made by the host
    agent when the candidate asks for one. This is that ask: `REQUESTED`
    means it is waiting to be picked up, `ANSWERED` means at least one
    batch came back and `jobs_reviewed` says how many postings the host
    actually judged. It never claims the whole shortlist was judged.
    """

    scan_id: str
    status: str
    jobs_requested: int
    jobs_reviewed: int
    requested_at: datetime | None = None
    answered_at: datetime | None = None


class DashboardSummary(BaseModel):
    """The stat cards, and what each one counts."""

    new_matches: int
    shortlisted: int
    ready_to_apply: int
    applied: int
    needs_your_input: int
    #: The exact statuses behind each card, so a number is never a mystery.
    card_statuses: dict[str, list[str]]
    recommendations: list[RecommendedJob] = Field(default_factory=list)
    #: Who judged the recommended postings. `host_agent` means the calling
    #: agent judged them and no model ran; `model` means a stored fit score
    #: exists. The card labels the list by this and never as a model score
    #: when it was a host judgement.
    recommended_by: str | None = None
    #: The candidate's newest scan request, so an empty list can say whether
    #: a scan is waiting rather than looking like nothing was ever asked.
    fit_scan: FitScanState | None = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _candidate(principal: Any) -> CandidateId:
    """The authenticated candidate, as the domain's id."""
    return CandidateId(str(principal.candidate_id))


def _repositories(uow: SqlAlchemyUnitOfWork) -> _RepositoryBag:
    """The request's repositories, or a refusal that names the wiring fault."""
    repositories = uow.repositories
    if repositories is None:
        raise PermanentError(
            "the Unit ofWork is not active",
            details={"uow_type": type(uow).__name__},
        )
    return repositories


async def _count_jobs(
    uow: SqlAlchemyUnitOfWork,
    candidate_id: CandidateId,
    statuses: Sequence[JobStatus],
) -> int:
    """How many of the candidate's postings sit in these statuses, exactly.

    The port's `list_by_status` is paged and has no count method, so the
    count is the number of rows read across every page. `Page.has_more`
    is the loop condition, so the walk ends only when the repository
    says there is nothing left - the returned total is the row count at
    any size, never the page size.
    """
    repositories = _repositories(uow)
    total = 0
    for status in statuses:
        cursor: Cursor | None = None
        while True:
            page = await repositories.jobs.list_by_status(
                candidate_id=candidate_id,
                status=status,
                cursor=cursor,
                limit=COUNT_PAGE_SIZE,
            )
            total += len(page.items)
            if not page.has_more or page.next_cursor is None:
                break
            cursor = Cursor.decode(page.next_cursor)
    return total


async def _count_applications(
    uow: SqlAlchemyUnitOfWork,
    candidate_id: CandidateId,
    statuses: Sequence[ApplicationStatus],
) -> int:
    """How many of the candidate's applications sit in these statuses, exactly.

    The same walk as `_count_jobs`, over `applications` instead of `jobs`,
    and for the same reason: the port pages and cannot count in one call.
    """
    repositories = _repositories(uow)
    total = 0
    for status in statuses:
        cursor: Cursor | None = None
        while True:
            page = await repositories.applications.list_by_status(
                candidate_id=candidate_id,
                status=status,
                cursor=cursor,
                limit=COUNT_PAGE_SIZE,
            )
            total += sum(
                item.status is not ApplicationStatus.SUBMITTED or item.submitted_at is not None
                for item in page.items
            )
            if not page.has_more or page.next_cursor is None:
                break
            cursor = Cursor.decode(page.next_cursor)
    return total


def _recommended(job: JobRecord, match: JobMatchRecord) -> RecommendedJob:
    """One posting and its stored analysis, as the card list renders it."""
    location = job.location[0] if job.location else None
    return RecommendedJob(
        job_id=str(job.id),
        title=job.title,
        company=job.company,
        company_normalized=job.company_normalized,
        location=location,
        remote_type=job.remote_type,
        source=job.source,
        url=job.url,
        score=match.score,
        weighted_score=match.weighted_score,
        strengths=list(match.strengths),
        gaps=list(match.gaps),
        evaluated_by=match.model_version,
    )


async def _recommendations(
    uow: SqlAlchemyUnitOfWork,
    candidate_id: CandidateId,
    *,
    limit: int,
) -> list[RecommendedJob]:
    """The top-ranked postings the candidate has not acted on.

    Ranked by the stored `weighted_score`, skipping analyses already
    flagged shortlisted, postings the candidate has since shortlisted,
    applied to, had rejected, expired or withdrawn, and postings the
    candidate marked not interested themselves - a decision that is
    their own, so recommending the posting again would be noise rather
    than advice. A posting with no stored analysis has no score and is
    therefore not a recommendation: there is nothing to rank it by.
    """
    repositories = _repositories(uow)
    matches = await repositories.job_matches.list_for_candidate(
        candidate_id=candidate_id,
        limit=RECOMMENDATION_SCAN,
    )
    dismissed = await repositories.not_interested.marked_job_ids(
        candidate_id, [match.job_id for match in matches]
    )
    recommended: list[RecommendedJob] = []
    for match in matches:
        if match.is_shortlisted or match.job_id in dismissed:
            continue
        job = await repositories.jobs.get(match.job_id, candidate_id=candidate_id)
        if job is None or job.status in ACTED_ON_STATUSES:
            continue
        recommended.append(_recommended(job, match))
        if len(recommended) >= limit:
            break
    return recommended


def _judged_by(recommendations: Sequence[RecommendedJob]) -> str | None:
    """Who produced the stored judgements behind the list, if any.

    Every record carries the version of whatever judged it, so the list can
    say `host_agent` when the calling agent judged it and `model` when a fit
    score does. An empty list says nothing rather than guessing.
    """
    if not recommendations:
        return None
    if all(item.evaluated_by == HOST_MODEL_VERSION for item in recommendations):
        return HOST_MODEL_VERSION
    return "model"


async def _fit_scan_state(
    uow: SqlAlchemyUnitOfWork,
    candidate_id: CandidateId,
) -> FitScanState | None:
    """The candidate's newest scan request, or nothing if they never asked."""
    row = (
        await uow.session.execute(
            select(FitScanModel)
            .where(FitScanModel.candidate_id == str(candidate_id))
            .order_by(FitScanModel.requested_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    return FitScanState(
        scan_id=str(row.id),
        status=row.status,
        jobs_requested=int(row.jobs_requested),
        jobs_reviewed=int(row.jobs_reviewed),
        requested_at=row.requested_at,
        answered_at=row.answered_at,
    )


def _recommendation_limit(requested: int) -> int:
    """Clamp a requested recommendation count into the allowed range."""
    return max(1, min(requested, MAX_RECOMMENDATIONS))


def _statuses(card: str) -> list[str]:
    """The statuses one card counts, as the response publishes them."""
    return list(CARD_STATUSES[card])


__all__ = [
    "ACTED_ON_STATUSES",
    "CARD_STATUSES",
    "COUNT_PAGE_SIZE",
    "DEFAULT_RECOMMENDATIONS",
    "MAX_RECOMMENDATIONS",
    "NEW_MATCH_STATUSES",
    "RECOMMENDATION_SCAN",
    "DashboardSummary",
    "FitScanState",
    "RecommendedJob",
    "get_uow",
    "router",
]


# ---------------------------------------------------------------------------
# Endpoint
# ---------------------------------------------------------------------------


@router.get(
    "/summary",
    response_model=DashboardSummary,
    summary="The dashboard stat cards and recommended jobs",
)
async def dashboard_summary(
    *,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    limit: int = DEFAULT_RECOMMENDATIONS,
) -> DashboardSummary:
    """The §39 stat cards, candidate-scoped, plus recommended jobs.

    Scoped to the principal on every read: there is no parameter that
    could widen the scope, so a candidate sees their own counts and
    nobody else's - another candidate's rows read as zero, never as
    somebody's data and never as an error.
    """
    candidate_id = _candidate(principal)
    wanted = _recommendation_limit(limit)
    async with uow:
        new_matches = await _count_jobs(uow, candidate_id, NEW_MATCH_STATUSES)
        shortlisted = await _count_jobs(uow, candidate_id, (JobStatus.SHORTLISTED,))
        ready_to_apply = await _count_applications(
            uow, candidate_id, (ApplicationStatus.READY_FOR_REVIEW,)
        )
        applied = await _count_applications(uow, candidate_id, (ApplicationStatus.SUBMITTED,))
        # The card declares what it counts and the count obeys: reading the
        # statuses back out of `CARD_STATUSES` is what stops the two from
        # drifting, which is exactly how a newly actionable status used to sit
        # on the card while the number underneath it stayed at zero.
        needs_your_input = await _count_applications(
            uow,
            candidate_id,
            tuple(ApplicationStatus(status) for status in CARD_STATUSES["needs_your_input"]),
        )
        recommendations = await _recommendations(uow, candidate_id, limit=wanted)
        fit_scan = await _fit_scan_state(uow, candidate_id)
        await uow.commit()
    return DashboardSummary(
        new_matches=new_matches,
        shortlisted=shortlisted,
        ready_to_apply=ready_to_apply,
        applied=applied,
        needs_your_input=needs_your_input,
        card_statuses={card: _statuses(card) for card in CARD_STATUSES},
        recommendations=recommendations,
        recommended_by=_judged_by(recommendations),
        fit_scan=fit_scan,
    )
