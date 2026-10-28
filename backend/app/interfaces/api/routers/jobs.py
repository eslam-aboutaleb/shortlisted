"""Job endpoints: the candidate's postings, their fit, and the shortlist.

Three things in this module are deliberate, and are the reason it is not
a thin repository wrapper.

**The listing spans every status, and the cursor survives that.**
`JobRepository.list_by_status` requires an explicit status - there is no
"everything" query - so a listing with no `status` filter reads one
page *per* status and merges them. The merge is correct because the
repository's cursor is the `(discovered_at, id)` key, and that key is a
total order over rows rather than over statuses: every status is asked
for the rows strictly after the *same* cursor, so the union of those
answers is exactly the answer a status-agnostic query would give. The
cursor this endpoint emits is the position of the last row it
returned, so rows a text filter discarded between it and the scan's
frontier are re-read and discarded again - never skipped, never
repeated.

**A fit score is read or it is absent.** `job_matches` is the only
source of a score, and a posting no analysis has been written for is
listed with a null score. Zero is a real fit score; inventing one for a
posting nobody analysed would put a false number on a dashboard. The
five-dimension rubric behind the score is read the same way: it comes
back from `components` exactly as the ranking projection stored it, and
an analysis that carried none returns an empty list rather than five
dimensions nobody scored.

**A shortlist is a state change whose refusals name themselves.** The
statuses a shortlist may start from, and the terminal ones it may not,
are listed below as `JobStatus` members, and a refusal reports the
status the job is actually in. The one thing this endpoint cannot
report is *which* filter excluded a posting: spec §67's `FilterReason`
codes are published on the `job.filtered` event and are not persisted
per job, so naming one here would be inventing it.

**A "not interested" is the candidate's, never the posting's.** It is
stored in its own table and filtered out at read time, because the
employer's posting is unchanged by it: `jobs.status` stays where the
pipeline left it, and the listing and the dashboard's recommendations
simply do not offer a dismissed posting until the decision is undone.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final

from fastapi import APIRouter, Depends, Request
from fastapi import status as http_status
from fastapi.responses import JSONResponse

from app.application.job.interest import (
    clear_not_interested,
    dismissed_job_ids,
    record_not_interested,
)
from app.domain.common.errors import NeedsUserActionError, PermanentError
from app.domain.common.ids import CandidateId, JobId
from app.domain.common.pagination import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, Cursor, clamp_page_size
from app.domain.common.text_norm import JobStatus
from app.domain.job.interest import NotInterestedDecision
from app.domain.job.salary import MoneyRange, NormalizedSalary, SalaryInfo
from app.domain.matching.fit_score import DimensionScore
from app.domain.matching.ports import JobMatchRecord
from app.domain.ports import JobRecord
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.middleware.errors import PROBLEM_TYPE, problem, trace_id_of
from app.interfaces.api.routers.deps import Depends_principal
from app.interfaces.api.schemas.jobs import (
    ConvertedSalaryPayload,
    FitDimension,
    FitExplanation,
    JobDetail,
    JobListResponse,
    JobSummary,
    MoneyPayload,
    MoneyRangePayload,
    NormalizedSalaryPayload,
    NotInterestedPayload,
    NotInterestedRequest,
    NotInterestedResponse,
    OriginalSalaryPayload,
    RefreshListingRequest,
    SalaryPayload,
    ShortlistResponse,
)

if TYPE_CHECKING:
    # The repository bag is private to the UoW module, but it is exactly what
    # `Depends(get_uow)` produces, and naming it here is what lets this router
    # be checked against the repositories it calls rather than against `Any`.
    from app.infrastructure.db.uow import _RepositoryBag

router = APIRouter(prefix="/jobs", tags=["jobs"])

#: Statuses a candidate may shortlist a job from.
SHORTLISTABLE: Final[frozenset[JobStatus]] = frozenset(
    {
        JobStatus.DISCOVERED,
        JobStatus.NORMALIZED,
        JobStatus.ENRICHED,
        JobStatus.SCORED,
    }
)

#: Statuses a job cannot be shortlisted from. The reason a refusal reports is the
#: status the job is in, lower-cased, because that is the only thing the database
#: holds: a `REJECTED` posting records no filter that rejected it, and spec §67's
#: `FilterReason` codes travel on the `job.filtered` event, not on the row.
#:
#: `APPLIED` is here for the same reason the others are: a posting already
#: submitted to is not a candidate.
NOT_SHORTLISTABLE: Final[frozenset[JobStatus]] = frozenset(
    {
        JobStatus.REJECTED,
        JobStatus.EXPIRED,
        JobStatus.WITHDRAWN,
        JobStatus.APPLIED,
    }
)

#: The status a job returns to when its shortlist is removed: the stage the
#: pipeline left it at, which is the last one a shortlist may start from.
UNSHORTLISTED: Final[JobStatus] = JobStatus.SCORED

#: Rows one request may read per status while filling a page.
#:
#: A text filter has no counterpart in the repository's `WHERE` clause, so a
#: sparse query has to read past rows it will not return. This bounds that
#: read: a request stops after this many rows per status and reports
#: `has_more`, so a page is never assembled by scanning an unbounded table.
MAX_SCAN_ROWS_PER_STATUS: Final[int] = 4 * MAX_PAGE_SIZE


# ---------------------------------------------------------------------------
# Dependencies
# ---------------------------------------------------------------------------


def get_uow() -> SqlAlchemyUnitOfWork:
    """FastAPI dependency: a transaction boundary."""
    return SqlAlchemyUnitOfWork()


Depends_uow = Depends(get_uow)


# ---------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------


class _NotShortlistableError(Exception):
    """A job whose current status rules out a shortlist, and why."""

    def __init__(self, status: JobStatus, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


def _problem(
    request: Request,
    *,
    status_code: int,
    title: str,
    detail: str,
    code: str,
    extra: dict[str, Any] | None = None,
) -> JSONResponse:
    """A problem+json body, carrying what a refusal has to explain itself."""
    return JSONResponse(
        status_code=status_code,
        content=problem(
            status_code=status_code,
            title=title,
            detail=detail,
            code=code,
            trace_id=trace_id_of(request),
            extra=extra,
        ),
        media_type=PROBLEM_TYPE,
    )


def _no_job(request: Request, job_id: str) -> JSONResponse:
    """The 404 every endpoint answers with for a job that is not the candidate's.

    One refusal for both "no such id" and "not your id": a job belonging to
    another candidate must not be distinguishable from one never discovered.
    """
    return _problem(
        request,
        status_code=http_status.HTTP_404_NOT_FOUND,
        title="Not found",
        detail=f"no job {job_id!r} for this candidate",
        code="job_not_found",
    )


def _shortlist_refusal(
    request: Request, job_id: str, refusal: _NotShortlistableError
) -> JSONResponse:
    """The 409 a refused shortlist earns, naming the status and its reason."""
    return _problem(
        request,
        status_code=http_status.HTTP_409_CONFLICT,
        title="This job cannot be shortlisted",
        detail=(
            f"job {job_id} is {refusal.status.value} and cannot be shortlisted: {refusal.reason}"
        ),
        code="job_not_shortlistable",
        extra={
            "job_id": job_id,
            "status": refusal.status.value,
            "reasons": [refusal.reason],
        },
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _candidate(principal: Any) -> CandidateId:
    """The authenticated candidate, as the domain's id."""
    return CandidateId(str(principal.candidate_id))


def _repositories(uow: SqlAlchemyUnitOfWork) -> _RepositoryBag:
    """The request's repositories, or a refusal that names the wiring fault.

    A UnitOfWork publishes its repositories on `__aenter__`, so a missing bag
    can only mean the dependency was overridden with something that is not one.
    """
    repositories = uow.repositories
    if repositories is None:
        raise PermanentError("the Unit ofWork is not active")
    return repositories


def _order_key(record: JobRecord) -> tuple[datetime, str]:
    """The key the repository's cursor orders by, as a comparable pair."""
    return (record.discovered_at, str(record.id))


def _money(value: Any) -> MoneyPayload | None:
    """A `Money` as it travels: a decimal string and its currency.

    Not a float. Binary floats cannot represent a currency amount without
    drift, and a salary floor that has drifted is a wrong salary.
    """
    if value is None:
        return None
    return MoneyPayload(amount=str(value.amount), currency=value.currency)


def _range(value: MoneyRange | None) -> MoneyRangePayload | None:
    if value is None:
        return None
    return MoneyRangePayload(min=_money(value.min), max=_money(value.max))


def _normalized(value: NormalizedSalary | None) -> NormalizedSalaryPayload | None:
    if value is None:
        return None
    return NormalizedSalaryPayload(annual=_range(value.annual), monthly=_range(value.monthly))


def _salary(salary: SalaryInfo | None) -> SalaryPayload | None:
    """The whole salary value object, or None when the posting disclosed nothing."""
    if salary is None:
        return None
    return SalaryPayload(
        original=OriginalSalaryPayload(
            min=_money(salary.original.min),
            max=_money(salary.original.max),
            currency=salary.original.currency,
            period=salary.original.period.value,
            raw_text=salary.original.raw_text,
        ),
        normalized=NormalizedSalaryPayload(
            annual=_range(salary.normalized.annual),
            monthly=_range(salary.normalized.monthly),
        ),
        converted=ConvertedSalaryPayload(
            egp=_normalized(salary.converted.egp),
            usd=_normalized(salary.converted.usd),
        ),
        bonus=_money(salary.bonus),
        equity_raw=salary.equity_raw,
        state=salary.state.value,
    )


def _job_fields(
    record: JobRecord,
    match: JobMatchRecord | None,
    not_interested: NotInterestedDecision | None = None,
) -> dict[str, Any]:
    """Every field the listing and the detail share.

    The fit numbers are absent rather than zero when no analysis is stored:
    `fit_score` is `None` for a posting nobody analysed, which is a
    different statement from "a fit of zero", and the rubric is an empty
    list rather than five dimensions nobody scored.
    """
    return {
        "id": str(record.id),
        "title": record.title,
        "company": record.company,
        "source": record.source,
        "url": record.url,
        "status": record.status.value,
        "remote_type": record.remote_type,
        "employment_type": record.employment_type,
        "seniority": record.seniority.value,
        "location": list(record.location),
        "tags": list(record.tags),
        "posted_at": record.posted_at,
        "discovered_at": record.discovered_at,
        "deadline": record.deadline,
        "apply_url": record.apply_url,
        "easy_apply": record.easy_apply,
        "salary": _salary(record.salary),
        "fit_score": (match.score if match is not None else None),
        "fit_weighted_score": (match.weighted_score if match is not None else None),
        "fit_dimension_scores": _dimensions(match),
        "strengths": (list(match.strengths) if match is not None else []),
        "gaps": (list(match.gaps) if match is not None else []),
        "not_interested": (
            None
            if not_interested is None
            else NotInterestedPayload(
                reason=not_interested.reason, decided_at=not_interested.decided_at
            )
        ),
    }


def _dimensions(match: JobMatchRecord | None) -> list[FitDimension]:
    """The stored five-dimension rubric, as the analysis reported it.

    Read from `components`, where the ranking projection put it, and
    never derived here: a v1 analysis carries no rubric and an entry
    that is not one of the five the rubric names is dropped rather
    than served, because `DimensionScore`'s own invariants are the
    boundary of what may be called a dimension.
    """
    if match is None:
        return []
    stored = match.components.get("dimension_scores")
    if not isinstance(stored, list):
        return []
    dimensions: list[FitDimension] = []
    for entry in stored:
        if not isinstance(entry, Mapping):
            continue
        try:
            dimension = DimensionScore.from_dict(entry)
        except PermanentError:
            continue
        dimensions.append(
            FitDimension(
                dimension=dimension.dimension,
                score=dimension.score,
                evidence_tier=dimension.evidence_tier,
                evidence=list(dimension.evidence),
                gaps=list(dimension.gaps),
            )
        )
    return dimensions


def _explanations(match: JobMatchRecord | None) -> list[FitExplanation]:
    """Why the posting scored as it did, as stored.

    The ranking's own `reasons` sit beside the analysis's strengths and gaps:
    together they are the stored explanation, and nothing here is derived at
    read time.
    """
    if match is None:
        return []
    explanations = [FitExplanation(kind="strength", text=text) for text in match.strengths]
    explanations.extend(FitExplanation(kind="gap", text=text) for text in match.gaps)
    reasons = match.components.get("reasons")
    if isinstance(reasons, list):
        explanations.extend(
            FitExplanation(kind="reason", text=str(reason))
            for reason in reasons
            if isinstance(reason, str)
        )
    return explanations


async def _record(
    uow: SqlAlchemyUnitOfWork, candidate_id: CandidateId, job_id: str
) -> JobRecord | None:
    """The candidate's job, or None for "no such id" and "not yours" alike."""
    return await _repositories(uow).jobs.get(JobId(job_id), candidate_id=candidate_id)


async def _decision(
    uow: SqlAlchemyUnitOfWork, candidate_id: CandidateId, job_id: JobId
) -> NotInterestedDecision | None:
    """The candidate's "not interested" decision for one posting, if any."""
    return await _repositories(uow).not_interested.get(job_id, candidate_id=candidate_id)


async def _dismissed(
    uow: SqlAlchemyUnitOfWork, candidate_id: CandidateId, records: list[JobRecord]
) -> frozenset[str]:
    """The job ids among `records` the candidate marked not interested.

    A dismissal is the candidate's own decision and not a posting state,
    so it is filtered out at read time from the decision store. The
    question is asked of the rows the scan already produced, so a page
    never pays for the candidate's whole dismissal history to answer
    what twenty postings ask.
    """
    if not records:
        return frozenset()
    marked = await dismissed_job_ids(
        uow=uow, candidate_id=candidate_id, job_ids=[record.id for record in records]
    )
    return frozenset(str(job_id) for job_id in marked)


async def _matches_for(
    uow: SqlAlchemyUnitOfWork, candidate_id: CandidateId, records: list[JobRecord]
) -> dict[str, JobMatchRecord]:
    """The stored analyses of these jobs, by job id.

    One snapshot normally answers a whole page; a job outside it is asked for
    by id rather than reported as unscored, so a candidate holding more
    analyses than one snapshot still gets every score.
    """
    matches = _repositories(uow).job_matches
    by_id = {
        str(match.job_id): match
        for match in await matches.list_for_candidate(
            candidate_id=candidate_id, limit=MAX_PAGE_SIZE
        )
    }
    for record in records:
        if str(record.id) in by_id:
            continue
        found = await matches.get(job_id=record.id)
        if found is not None:
            by_id[str(record.id)] = found
    return by_id


def _matches_search(record: JobRecord, needle: str) -> bool:
    """Whether a posting matches a free-text query.

    Title, employer and location: the three fields a candidate types a
    search term into. An empty needle matches everything, which is what
    makes this a no-op when no `search` was asked for.
    """
    if not needle:
        return True
    haystacks = (record.title, record.company, *record.location)
    return any(needle in value.casefold() for value in haystacks)


def _statuses_in_scope(requested: JobStatus | None) -> tuple[JobStatus, ...]:
    """The statuses one listing reads: the one asked for, or all of them."""
    return (requested,) if requested is not None else tuple(JobStatus)


async def _scan(
    uow: SqlAlchemyUnitOfWork,
    *,
    candidate_id: CandidateId,
    statuses: tuple[JobStatus, ...],
    source: str | None,
    needle: str,
    cursor: Cursor | None,
    limit: int,
) -> tuple[list[JobRecord], bool]:
    """Read forward from `cursor` across every status in scope.

    Returns the merged rows in the cursor's order, and whether a status was
    still truncated when the scan stopped. Truncation is reported rather than
    resolved: a status that still holds rows *may* hold a match further on,
    and only the next page can say so.
    """
    repositories = _repositories(uow)
    positions: dict[JobStatus, Cursor | None] = dict.fromkeys(statuses, cursor)
    remaining = MAX_SCAN_ROWS_PER_STATUS
    found: list[JobRecord] = []
    while True:
        batch: list[JobRecord] = []
        truncated = False
        for job_status in statuses:
            page = await repositories.jobs.list_by_status(
                candidate_id=candidate_id,
                status=job_status,
                source=source,
                cursor=positions[job_status],
                limit=limit,
            )
            if not page.items:
                continue
            last = page.items[-1]
            positions[job_status] = Cursor(created_at=last.discovered_at, entity_id=str(last.id))
            batch.extend(page.items)
            truncated = truncated or page.has_more
            remaining -= len(page.items)
        if not batch:
            return (found, False)
        batch.sort(key=_order_key)
        found.extend(record for record in batch if _matches_search(record, needle))
        if not truncated:
            # Every status ran dry, so this is the whole result.
            return (found, False)
        if len(found) >= limit or remaining <= 0:
            return (found, True)


def _shortlist_target(record: JobRecord) -> JobStatus:
    """The status a shortlist puts this job in, or the refusal that stops it.

    The rule is a table over `JobStatus` members, never a comparison of
    strings, so a status the lifecycle has not heard of is refused rather
    than silently accepted. Shortlisting what is already shortlisted is the
    same answer, not an error: the endpoint is a toggle the UI may fire twice.
    """
    if record.status is JobStatus.SHORTLISTED:
        return record.status
    if record.status in SHORTLISTABLE:
        return JobStatus.SHORTLISTED
    raise _NotShortlistableError(record.status, record.status.value.lower())


def _unshortlist_target(record: JobRecord) -> JobStatus:
    """The status removing a shortlist puts this job in.

    A job that is not shortlisted keeps the status it has: `REJECTED` stays
    rejected, because dropping a shortlist is not a way to overturn a
    filter's verdict.
    """
    return UNSHORTLISTED if record.status is JobStatus.SHORTLISTED else record.status


async def _save_shortlist_status(
    uow: SqlAlchemyUnitOfWork, record: JobRecord, target: JobStatus
) -> None:
    jobs = _repositories(uow).jobs
    changed = await jobs.compare_and_set_status(
        record.id, candidate_id=record.candidate_id, expected=record.status, status=target
    )
    if changed is None:
        current = await jobs.get(record.id, candidate_id=record.candidate_id)
        if current is None or current.status is not target:
            raise NeedsUserActionError(
                "Job state changed; refresh its details before changing the shortlist"
            )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get(
    "",
    response_model=JobListResponse,
    summary="List the candidate's jobs",
)
async def list_jobs(
    *,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    status: JobStatus | None = None,
    source: str | None = None,
    search: str | None = None,
    cursor: str | None = None,
    limit: int = DEFAULT_PAGE_SIZE,
) -> JobListResponse:
    """One page of the candidate's jobs, oldest discovery first.

    Scoped to the principal: there is no parameter that could widen it, and
    a `candidate_id` on the query string is not one. With no `status` the
    listing spans every status in the lifecycle; the order and the cursor are
    the repository's own, so a job discovered between two pages cannot shift
    the window the second page reads.
    """
    candidate_id = _candidate(principal)
    size = clamp_page_size(limit)
    needle = search.strip().casefold() if search else ""
    async with uow:
        rows, truncated = await _scan(
            uow,
            candidate_id=candidate_id,
            statuses=_statuses_in_scope(status),
            source=source,
            needle=needle,
            cursor=(Cursor.decode(cursor) if cursor else None),
            limit=size,
        )
        # A dismissed posting is dropped before the page is cut, exactly
        # as a row the text filter discarded is: the cursor stays the
        # position of the last row returned, so a dismissal between two
        # pages is re-read and dropped again - never skipped, never
        # repeated.
        dismissed = await _dismissed(uow, candidate_id, rows)
        rows = [record for record in rows if str(record.id) not in dismissed]
        page = rows[:size]
        # More rows either survived the merge past the page boundary, or a
        # status was still being read - and a status still being read may
        # hold a match further on. Both are reported; neither is guessed.
        has_more = truncated or len(rows) > size
        matches = await _matches_for(uow, candidate_id, page)
        await uow.commit()
    last = page[-1] if page else None
    return JobListResponse(
        # Every row of the page is one the candidate has not dismissed,
        # so `not_interested` stays null on a listing by construction and
        # is not looked up per row.
        items=[JobSummary(**_job_fields(record, matches.get(str(record.id)))) for record in page],
        next_cursor=(
            Cursor(created_at=last.discovered_at, entity_id=str(last.id)).encode()
            if has_more and last is not None
            else None
        ),
        has_more=has_more,
    )


@router.get(
    "/{job_id}",
    response_model=JobDetail,
    summary="Fetch one job with its match analysis",
    responses={http_status.HTTP_404_NOT_FOUND: {"description": "No such job"}},
)
async def get_job(
    job_id: str,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> JobDetail | JSONResponse:
    """The posting in full, with the fit analysis the ranking layer stored.

    The job is resolved for the principal first, so a job id belonging to
    somebody else is refused before its analysis is even looked up.
    """
    candidate_id = _candidate(principal)
    async with uow:
        record = await _record(uow, candidate_id, job_id)
        if record is None:
            return _no_job(request, job_id)
        match = await _repositories(uow).job_matches.get(job_id=record.id)
        decision = await _decision(uow, candidate_id, record.id)
        await uow.commit()
    return JobDetail(
        **_job_fields(record, match, decision),
        description_text=record.description_text,
        requirements=list(record.requirements),
        preferred_requirements=list(record.preferred_requirements),
        skills=list(record.skills),
        fit_model_version=(match.model_version if match is not None else None),
        fit_prompt_version=(match.prompt_version if match is not None else None),
        explanations=_explanations(match),
        listing_evidence=record.raw_source_data.get("agent_listing_evidence"),
        search_review=record.raw_source_data.get("agent_search_review"),
    )


@router.post("/{job_id}/refresh", response_model=None)
async def refresh_job(
    job_id: str,
    body: RefreshListingRequest,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> dict[str, Any] | JSONResponse:
    from app.interfaces.api.listing_evidence import refresh_owned_listing

    async with uow:
        record = await _record(uow, _candidate(principal), job_id)
        if record is None:
            return _no_job(request, job_id)
        record = await refresh_owned_listing(
            record, request=request, uow=uow, country=body.eligibility_country
        )
        await uow.commit()
        evidence = record.raw_source_data["agent_listing_evidence"]
        return {
            "job_id": str(record.id),
            "status": evidence["status"],
            "listing_evidence": evidence,
        }


@router.post(
    "/{job_id}/shortlist",
    response_model=ShortlistResponse,
    summary="Shortlist a job",
    responses={
        http_status.HTTP_404_NOT_FOUND: {"description": "No such job"},
        http_status.HTTP_409_CONFLICT: {"description": "The job cannot be shortlisted"},
    },
)
async def shortlist_job(
    job_id: str,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> ShortlistResponse | JSONResponse:
    """Move the job to `SHORTLISTED`."""
    candidate_id = _candidate(principal)
    async with uow:
        record = await _record(uow, candidate_id, job_id)
        if record is None:
            return _no_job(request, job_id)
        try:
            target = _shortlist_target(record)
        except _NotShortlistableError as refusal:
            return _shortlist_refusal(request, str(record.id), refusal)
        await _save_shortlist_status(uow, record, target)
        await uow.commit()
    return ShortlistResponse(job_id=str(record.id), status=target.value, shortlisted=True)


@router.delete(
    "/{job_id}/shortlist",
    response_model=ShortlistResponse,
    summary="Remove a job from the shortlist",
    responses={http_status.HTTP_404_NOT_FOUND: {"description": "No such job"}},
)
async def unshortlist_job(
    job_id: str,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> ShortlistResponse | JSONResponse:
    """Move the job back out of `SHORTLISTED`.

    A job that is not shortlisted is left exactly as it is, so removing a
    shortlist twice is as harmless as adding one twice.
    """
    candidate_id = _candidate(principal)
    async with uow:
        record = await _record(uow, candidate_id, job_id)
        if record is None:
            return _no_job(request, job_id)
        target = _unshortlist_target(record)
        await _save_shortlist_status(uow, record, target)
        await uow.commit()
    return ShortlistResponse(job_id=str(record.id), status=target.value, shortlisted=False)


@router.post(
    "/{job_id}/not-interested",
    response_model=NotInterestedResponse,
    summary="Record that a job does not interest the candidate",
    responses={http_status.HTTP_404_NOT_FOUND: {"description": "No such job"}},
)
async def not_interested_job(
    job_id: str,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    payload: NotInterestedRequest | None = None,
) -> NotInterestedResponse | JSONResponse:
    """Dismiss one of the candidate's own postings, with an optional reason.

    Nothing is written to the posting: `jobs.status` is the pipeline's
    column, and a candidate's decision is not a statement about the
    employer's listing. The decision is what makes the posting stop
    appearing in this candidate's own listing and recommendations, and
    undoing it brings the posting back exactly as it was.
    """
    candidate_id = _candidate(principal)
    reason = payload.reason if payload is not None else None
    async with uow:
        record = await _record(uow, candidate_id, job_id)
        if record is None:
            return _no_job(request, job_id)
        stored = await record_not_interested(
            uow=uow,
            candidate_id=candidate_id,
            job_id=record.id,
            reason=reason,
        )
    return NotInterestedResponse(
        job_id=str(record.id),
        not_interested=True,
        reason=stored.reason,
        decided_at=stored.decided_at,
    )


@router.delete(
    "/{job_id}/not-interested",
    response_model=NotInterestedResponse,
    summary="Undo the candidate's not-interested decision",
    responses={http_status.HTTP_404_NOT_FOUND: {"description": "No such job"}},
)
async def restore_interested_job(
    job_id: str,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> NotInterestedResponse | JSONResponse:
    """Undo a dismissal, restoring the posting to the candidate's own views.

    A dismissal that was never made is removed just as quietly: the
    endpoint is a toggle a UI may fire twice, and "already interested"
    is not a failure.
    """
    candidate_id = _candidate(principal)
    async with uow:
        record = await _record(uow, candidate_id, job_id)
        if record is None:
            return _no_job(request, job_id)
        await clear_not_interested(uow=uow, candidate_id=candidate_id, job_id=record.id)
    return NotInterestedResponse(job_id=str(record.id), not_interested=False)


__all__ = [
    "MAX_SCAN_ROWS_PER_STATUS",
    "NOT_SHORTLISTABLE",
    "SHORTLISTABLE",
    "UNSHORTLISTED",
    "router",
]
