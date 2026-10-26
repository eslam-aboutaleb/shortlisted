"""Analytics endpoints (spec §55).

Two surfaces, one read model. `/funnel` is the pipeline shape: how many
postings reached each stage, and how the candidate's applications group four
ways. `/responses` is the outcome view: what happened to the applications
that were actually sent, and over time.

**Two rules run through both, and they are why the payloads look the way they
do.**

First, **a count is a count.** Every number is either measured — a real row
count, published with the statuses behind it — or reported as
`supported: false` with `count: null` and a note naming the part of the schema
that is missing. A `0` is never invented for a stage nothing measured. The
funnel's `filtered` stage is the standing example; on the outcome view,
`responses`, `interviews` and `offers` are three more, for a structural reason
rather than a missing feature (see `RESPONSES_UNMEASURED`).

Second, **every read is candidate-scoped by construction.** There is no
parameter that could widen it: the principal supplies the `candidate_id` and a
posting the candidate cannot read is not read at all, so another candidate's
row is a zero or a `404`, never data.

**Groupings name their column.** `source`, `company`, `role` and `location`
are four different questions and four different columns; the payload says
which column answered each. Each is a top-N ranking, so a truncated list says
`truncated: true` rather than looking like the whole distribution. An
application whose posting cannot be read is counted under `unknown` - never
dropped, because a dropped row is a total that does not add up.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any, Final, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, JobId
from app.domain.common.pagination import MAX_PAGE_SIZE, Cursor
from app.domain.common.text_norm import JobStatus
from app.domain.job.salary import MoneyRange
from app.domain.matching.ports import JobMatchRecord
from app.domain.ports import ApplicationRecord, ApplicationStatus, JobRecord
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.routers.deps import Depends_principal
from app.interfaces.api.schemas.analytics import (
    CurrencyAverage,
    MeasuredAverage,
    MeasuredCount,
    MeasuredRate,
    OutcomeCounts,
    ResponseAnalytics,
    SalaryAverages,
    WeeklyOutcome,
)

if TYPE_CHECKING:
    from app.infrastructure.db.uow import _RepositoryBag

router = APIRouter(prefix="/analytics", tags=["analytics"])

#: Rows per page while counting and while grouping. Not a cap on a total -
#: the walk continues until the repository reports no more pages - only the
#: unit of work.
COUNT_PAGE_SIZE: Final = 200

#: How many groups a caller gets per dimension unless it asks for another
#: number.
DEFAULT_TOP: Final = 10

#: The key a group carries when the column behind it is empty or the posting
#: behind the application cannot be read. Distinct from any real value, so
#: "we do not know" is never mistaken for a bucket somebody is in.
UNKNOWN: Final = "unknown"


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


class FunnelStage(BaseModel):
    """One pipeline stage, and exactly what its number counts.

    `count` is `None` when `supported` is `False`. A stage that was never
    measured must not be able to look like a stage that measured nothing,
    which is why the two states are different types on the wire rather
    than the same zero.
    """

    stage: str
    #: The table the count reads: `jobs` or `applications`.
    entity: str
    #: The statuses counted, verbatim from the domain enums.
    statuses: list[str]
    count: int | None
    supported: bool
    #: Why a stage is unsupported, when it is.
    note: str | None = None


class GroupCount(BaseModel):
    """One group's key and how many applications it holds."""

    key: str
    count: int


class DimensionGroups(BaseModel):
    """One grouping question, answered by one column."""

    dimension: str
    #: The column the grouping reads, so the question is answerable.
    column: str
    groups: list[GroupCount] = Field(default_factory=list)
    #: True when more distinct keys exist than `top` returned.
    truncated: bool = False


class FunnelAnalytics(BaseModel):
    """The funnel skeleton and the application groupings."""

    stages: list[FunnelStage]
    applications_by: list[DimensionGroups]
    #: The per-dimension group cap that produced `applications_by`.
    top: int


# ---------------------------------------------------------------------------
# Stage definitions
# ---------------------------------------------------------------------------


def _job_stage(stage: str, status: JobStatus) -> FunnelStage:
    """A stage backed by one posting status."""
    return FunnelStage(
        stage=stage,
        entity="jobs",
        statuses=[status.value],
        count=0,
        supported=True,
    )


def _application_stage(stage: str, status: ApplicationStatus) -> FunnelStage:
    """A stage backed by one application status."""
    return FunnelStage(
        stage=stage,
        entity="applications",
        statuses=[status.value],
        count=0,
        supported=True,
    )


#: `filtered` has no row set to count, and the pipeline is the reason.
FILTERED_UNSUPPORTED: Final = (
    "no row holds a filtered-out posting: the discovery pipeline publishes a "
    "job.filtered event and records search_runs.jobs_filtered_out, but it "
    "persists only the shortlist, so jobs.status = REJECTED is empty by "
    "construction. This is unmeasured, not zero."
)

#: The stages in pipeline order, with the unsupported one in its place.
STAGE_ORDER: Final[tuple[str, ...]] = (
    "discovered",
    "normalized",
    "filtered",
    "scored",
    "shortlisted",
    "ready",
    "applied",
)


def _stage_templates() -> tuple[FunnelStage, ...]:
    """The stage list every response starts from, counts still zero."""
    return (
        _job_stage("discovered", JobStatus.DISCOVERED),
        _job_stage("normalized", JobStatus.NORMALIZED),
        FunnelStage(
            stage="filtered",
            entity="jobs",
            statuses=[JobStatus.REJECTED.value],
            count=None,
            supported=False,
            note=FILTERED_UNSUPPORTED,
        ),
        _job_stage("scored", JobStatus.SCORED),
        _job_stage("shortlisted", JobStatus.SHORTLISTED),
        _application_stage("ready", ApplicationStatus.READY_FOR_REVIEW),
        _application_stage("applied", ApplicationStatus.SUBMITTED),
    )


#: One grouping question, the column that answers it, and how to read it off
#: a posting. `locations` is a list, so the first entry is the one the card
#: shows; a posting with none is grouped under `unknown`.
DimensionOfJob = Callable[[JobRecord], str | None]

DIMENSIONS: Final[tuple[tuple[str, str, DimensionOfJob], ...]] = (
    ("source", "jobs.source", lambda job: job.source),
    ("company", "jobs.company_normalized", lambda job: job.company_normalized),
    ("role", "jobs.title", lambda job: job.title),
    ("location", "jobs.locations[0]", lambda job: job.location[0] if job.location else None),
)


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


async def _all_applications(
    uow: SqlAlchemyUnitOfWork,
    candidate_id: CandidateId,
) -> list[ApplicationRecord]:
    """Every application the candidate owns, newest first.

    One walk rather than one per status: the groupings need all of them,
    and `status=None` is the one value the port accepts for "no filter".
    """
    repositories = _repositories(uow)
    rows: list[ApplicationRecord] = []
    cursor: Cursor | None = None
    while True:
        page = await repositories.applications.list_by_status(
            candidate_id=candidate_id,
            status=None,
            cursor=cursor,
            limit=COUNT_PAGE_SIZE,
        )
        rows.extend(page.items)
        if not page.has_more or page.next_cursor is None:
            return rows
        cursor = Cursor.decode(page.next_cursor)


async def _jobs_by_id(
    uow: SqlAlchemyUnitOfWork,
    candidate_id: CandidateId,
    job_ids: Sequence[JobId],
) -> dict[str, JobRecord | None]:
    """Read each distinct posting once.

    `applications` carries a job id and nothing else, so the groupings need
    the postings behind it. One read per distinct id, memoised, because two
    applications to the same posting must not cost two queries.
    """
    repositories = _repositories(uow)
    resolved: dict[str, JobRecord | None] = {}
    for job_id in job_ids:
        key = str(job_id)
        if key not in resolved:
            resolved[key] = await repositories.jobs.get(job_id, candidate_id=candidate_id)
    return resolved


async def _count(
    uow: SqlAlchemyUnitOfWork,
    candidate_id: CandidateId,
    *,
    entity: str,
    status: str,
) -> int:
    """How many of the candidate's rows in `entity` carry `status`, exactly.

    The port pages and cannot count in one call, so the count is every row
    read across every page. `Page.has_more` ends the walk only when the
    repository says there is nothing left, so the total is the row count
    at any size and never the page size.
    """
    repositories = _repositories(uow)
    total = 0
    cursor: Cursor | None = None
    while True:
        # Two `Page` types, two variables: they are only read through
        # `has_more`, `next_cursor` and `len(items)`, but they are not the
        # same generic type and a checker is right to say so.
        if entity == "jobs":
            job_page = await repositories.jobs.list_by_status(
                candidate_id=candidate_id,
                status=JobStatus(status),
                cursor=cursor,
                limit=COUNT_PAGE_SIZE,
            )
            page_items, has_more, next_cursor = (
                len(job_page.items),
                job_page.has_more,
                job_page.next_cursor,
            )
        else:
            application_page = await repositories.applications.list_by_status(
                candidate_id=candidate_id,
                status=ApplicationStatus(status),
                cursor=cursor,
                limit=COUNT_PAGE_SIZE,
            )
            page_items, has_more, next_cursor = (
                sum(
                    item.status is not ApplicationStatus.SUBMITTED or item.submitted_at is not None
                    for item in application_page.items
                ),
                application_page.has_more,
                application_page.next_cursor,
            )
        total += page_items
        if not has_more or next_cursor is None:
            return total
        cursor = Cursor.decode(next_cursor)


def _group(
    applications: Sequence[ApplicationRecord],
    postings: dict[str, JobRecord | None],
    read: DimensionOfJob,
    *,
    top: int,
) -> tuple[list[GroupCount], bool]:
    """Count applications per key of one dimension, highest first.

    Ordering is `count` descending then key ascending, so the same data
    always renders the same list. `truncated` is True when a key exists
    that this response left out - the difference between "these are all
    of them" and "these are the biggest few".
    """
    counts: dict[str, int] = {}
    for application in applications:
        job = postings.get(str(application.job_id))
        raw = UNKNOWN if job is None else read(job)
        key = (raw or "").strip() or UNKNOWN
        counts[key] = counts.get(key, 0) + 1
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return (
        [GroupCount(key=key, count=count) for key, count in ordered[:top]],
        len(ordered) > top,
    )


def _top_of(requested: int) -> int:
    """Clamp a requested group count into the allowed range."""
    return max(1, min(requested, MAX_PAGE_SIZE))


# ---------------------------------------------------------------------------
# Endpoint
# ---------------------------------------------------------------------------


@router.get(
    "/funnel",
    response_model=FunnelAnalytics,
    summary="Pipeline funnel counts and application groupings",
)
async def funnel(
    *,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    top: int = DEFAULT_TOP,
) -> FunnelAnalytics:
    """Counts per pipeline stage, and applications grouped four ways.

    Scoped to the principal on every read. A stage this codebase cannot
    measure is reported as unsupported with a `null` count rather than as
    a zero, so an unmeasured funnel row can never be mistaken for an empty
    one.
    """
    candidate_id = _candidate(principal)
    limit = _top_of(top)
    async with uow:
        stages = list(_stage_templates())
        for stage in stages:
            if stage.supported:
                stage.count = await _count(
                    uow,
                    candidate_id,
                    entity=stage.entity,
                    status=stage.statuses[0],
                )
        applications = await _all_applications(uow, candidate_id)
        postings = await _jobs_by_id(
            uow,
            candidate_id,
            [application.job_id for application in applications],
        )
        await uow.commit()
    grouped = [
        DimensionGroups(
            dimension=dimension,
            column=column,
            groups=groups,
            truncated=truncated,
        )
        for dimension, column, read in DIMENSIONS
        for groups, truncated in [_group(applications, postings, read, top=limit)]
    ]
    return FunnelAnalytics(stages=stages, applications_by=grouped, top=limit)


# ---------------------------------------------------------------------------
# Outcome analytics (spec §55)
# ---------------------------------------------------------------------------

#: `responses`, `interviews` and `offers` have no row set, and the reason is
#: the schema rather than a missing feature. `ApplicationStatus` has no
#: `INTERVIEWED` and no `OFFER` member - the state machine stops at
#: `SUBMITTED` / `SUBMISSION_UNCERTAIN` / `REJECTED` - and no column records
#: what an employer replied. `REJECTED` is the only reply-shaped status the
#: machine can express and it is a rejection, so counting it as "a response"
#: would be inferring the other half of the question from the half that
#: happens to exist. Each is reported `supported: false` with a `null` count;
#: a `0` would claim a measurement that was never taken.
RESPONSES_UNMEASURED: Final = (
    "no row records an employer reply: applications.status has no INTERVIEWED "
    "or OFFER member (the state machine stops at SUBMITTED, "
    "SUBMISSION_UNCERTAIN and REJECTED) and no column stores what a recruiter "
    "answered. REJECTED is the only reply-shaped status and it is a rejection, "
    "so it cannot stand in for a response. This is unmeasured, not zero."
)
INTERVIEWS_UNMEASURED: Final = (
    "ApplicationStatus has no INTERVIEWED member and applications carries no "
    "interview column, so an interview is never recorded. This is unmeasured, "
    "not zero."
)
OFFERS_UNMEASURED: Final = (
    "ApplicationStatus has no OFFER member and applications carries no offer "
    "column, so an offer is never recorded. This is unmeasured, not zero."
)

#: The statuses that mean "the candidate sent this", which is the denominator
#: every rejection rate is measured against. `SUBMISSION_UNCERTAIN` is
#: deliberately excluded: nothing confirmed it went out, so counting it would
#: inflate the denominator with an application that may never have been sent.
SUBMITTED_STATUSES: Final[tuple[ApplicationStatus, ...]] = (ApplicationStatus.SUBMITTED,)

#: A salary average is rounded to the cent, half-up, like every other money
#: operation in the project.
MONEY_QUANTUM: Final = Decimal("0.01")


def _iso_week(moment: datetime) -> tuple[str, datetime]:
    """The ISO week label and its Monday, in UTC.

    `isocalendar()` is the label - which sorts chronologically as a string, so
    the timeline needs no separate sort key - and the Monday is the bucket's
    start, so a bucket is anchored to an actual instant.
    """
    local = moment.astimezone(UTC)
    year, week, _ = local.isocalendar()
    monday = (local - timedelta(days=local.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return f"{year}-W{week:02d}", monday


def _rate(
    name: str,
    numerator: int,
    denominator: int,
    *,
    supported: bool = True,
    note: str | None = None,
) -> MeasuredRate:
    """One ratio, with the two counts it is made of.

    There are two ways a ratio is not a number, and they are not the same:

    * **unsupported** - the numerator does not exist in the schema, so the
      ratio cannot be formed at all. `value` and `numerator` are `null`
      whatever the denominator is. Reporting `0 / submitted = 0.0` here would
      claim "no employer ever replied" out of a table that never records a
      reply, which is the fabricated zero this project refuses to publish.
    * **no denominator** - nothing was submitted, so there is no quotient.
      `value` is `null` and `supported` stays `True`, because the denominator
      *was* measured exactly; only its reciprocal is undefined.
    """
    if not supported:
        return MeasuredRate(
            name=name,
            value=None,
            numerator=None,
            denominator=denominator,
            supported=False,
            note=note,
        )
    if denominator == 0:
        return MeasuredRate(
            name=name,
            value=None,
            numerator=numerator,
            denominator=0,
            supported=True,
            note=note or "nothing was submitted, so there is no rate to state",
        )
    value = float(Decimal(numerator) / Decimal(denominator))
    return MeasuredRate(
        name=name,
        value=round(value, 6),
        numerator=numerator,
        denominator=denominator,
        supported=True,
        note=note,
    )


def _count_of(applications: Sequence[ApplicationRecord], *statuses: ApplicationStatus) -> int:
    """How many applications carry one of `statuses`."""
    wanted = set(statuses)
    return sum(
        1
        for application in applications
        if application.status in wanted
        and (
            application.status is not ApplicationStatus.SUBMITTED
            or application.submitted_at is not None
        )
    )


async def _matches_for(
    uow: SqlAlchemyUnitOfWork,
    postings: Mapping[str, JobRecord | None],
) -> dict[str, JobMatchRecord]:
    """The stored fit analysis for each readable posting.

    `job_matches` is keyed by `job_id` alone, so the candidate scope has to
    come from the posting: a posting the candidate cannot read is never asked
    about, which is what keeps another candidate's analysis out of the mean.
    That is also why this takes no `candidate_id` - the postings it is given
    are already the candidate's, and re-asserting the scope here would be a
    second place to get it wrong.
    """
    repositories = _repositories(uow)
    found: dict[str, JobMatchRecord] = {}
    for key, job in postings.items():
        if job is None:
            continue
        record = await repositories.job_matches.get(job_id=job.id)
        if record is not None:
            found[key] = record
    return found


def _mean(values: Sequence[float]) -> float | None:
    """The mean, or `None` when nothing was measured.

    An empty sequence is not a zero: there is no average of no numbers, and `0`
    would be a claim that the candidate scored nothing.
    """
    if not values:
        return None
    return round(sum(values) / len(values), 2)


def _salary_averages(postings: Mapping[str, JobRecord | None]) -> SalaryAverages:
    """The average annual base salary, per currency.

    No conversion: averaging across currencies needs a rate, and a rate nobody
    looked up is exactly the invention the spec forbids. Each posting
    contributes its own normalized annual range under its own currency, and a
    posting that stated nothing contributes nothing - counted as zero it would
    drag the mean down and read as "the market pays nothing".
    """
    buckets: dict[str, list[MoneyRange]] = {}
    for job in postings.values():
        if job is None or job.salary is None:
            continue
        annual = job.salary.normalized.annual
        currency = job.salary.original.currency
        if annual is None or currency is None:
            continue
        buckets.setdefault(currency, []).append(annual)

    entries = [_currency_average(currency, ranges) for currency, ranges in sorted(buckets.items())]
    return SalaryAverages(
        by_currency=entries,
        sample_size=sum(entry.postings for entry in entries),
        note=(
            None
            if entries
            else "no posting in this population stated a normalizable salary; "
            "an average over nothing is absent, not zero"
        ),
    )


def _currency_average(currency: str, ranges: Sequence[MoneyRange]) -> CurrencyAverage:
    """Mean of the annual minima and maxima inside one currency.

    `postings` is how many postings contributed, which is the sample size: a
    posting that stated a minimum but no maximum still counts as a posting,
    and the bound it did not state contributes to no mean rather than as zero.
    """
    return CurrencyAverage(
        currency=currency,
        postings=len(ranges),
        average_min_annual=_money_mean(_bound_amounts(ranges, "min")),
        average_max_annual=_money_mean(_bound_amounts(ranges, "max")),
    )


def _bound_amounts(ranges: Sequence[MoneyRange], bound: Literal["min", "max"]) -> list[Decimal]:
    """The stated annual bound of each posting, skipping the absent ones."""
    amounts: list[Decimal] = []
    for annual in ranges:
        money = annual.min if bound == "min" else annual.max
        if money is not None:
            amounts.append(money.amount)
    return amounts


def _money_mean(values: Sequence[Decimal]) -> str | None:
    """A currency mean as a decimal string, half-up to the cent."""
    if not values:
        return None
    total = sum(values, Decimal("0"))
    return str((total / Decimal(len(values))).quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP))


def _timeline(applications: Sequence[ApplicationRecord]) -> list[WeeklyOutcome]:
    """One bucket per ISO week that holds an application, oldest first.

    Two of the three rates are `null` in every bucket for the same structural
    reason the totals are, and `unmeasured_rates` names them so the `null` is
    never ambiguous between "nothing happened" and "nothing can be measured".
    """
    buckets: dict[tuple[str, datetime], list[ApplicationRecord]] = {}
    for application in applications:
        label, monday = _iso_week(application.submitted_at or application.created_at)
        buckets.setdefault((label, monday), []).append(application)

    weeks: list[WeeklyOutcome] = []
    for (label, monday), rows in sorted(buckets.items(), key=lambda item: item[0][1]):
        rejected = _count_of(rows, ApplicationStatus.REJECTED)
        submitted = _count_of(rows, *SUBMITTED_STATUSES)
        weeks.append(
            WeeklyOutcome(
                week=label,
                week_start=monday.date(),
                applications=len(rows),
                rejections=rejected,
                response_rate=None,
                interview_rate=None,
                rejection_rate=(None if submitted == 0 else round(rejected / submitted, 6)),
                unmeasured_rates=["response_rate", "interview_rate"],
            )
        )
    return weeks


@router.get(
    "/responses",
    response_model=ResponseAnalytics,
    summary="Outcome counts, rates, averages and a weekly timeline",
)
async def responses(
    *,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> ResponseAnalytics:
    """What happened to the applications the candidate actually sent.

    Scoped to the principal on every read, and a posting the candidate cannot
    read is not read at all - so another candidate's application, fit score or
    salary cannot move any number here.

    Three of the five outcome counts and two of the three rates are reported as
    unmeasurable with a `null`, because nothing in the schema records an
    employer reply, an interview or an offer. They are not zeros.
    """
    candidate_id = _candidate(principal)
    async with uow:
        applications = await _all_applications(uow, candidate_id)
        postings = await _jobs_by_id(
            uow,
            candidate_id,
            [application.job_id for application in applications],
        )
        matches = await _matches_for(uow, postings)
        await uow.commit()

    rejected = _count_of(applications, ApplicationStatus.REJECTED)
    submitted = _count_of(applications, *SUBMITTED_STATUSES)
    scores = [float(record.score) for record in matches.values()]
    return ResponseAnalytics(
        outcomes=OutcomeCounts(
            applications=MeasuredCount(
                key="applications",
                count=len(applications),
                supported=True,
                statuses=[status.value for status in ApplicationStatus],
            ),
            responses=MeasuredCount(
                key="responses",
                count=None,
                supported=False,
                note=RESPONSES_UNMEASURED,
            ),
            interviews=MeasuredCount(
                key="interviews",
                count=None,
                supported=False,
                note=INTERVIEWS_UNMEASURED,
            ),
            rejections=MeasuredCount(
                key="rejections",
                count=rejected,
                supported=True,
                statuses=[ApplicationStatus.REJECTED.value],
            ),
            offers=MeasuredCount(
                key="offers",
                count=None,
                supported=False,
                note=OFFERS_UNMEASURED,
            ),
        ),
        rates=[
            _rate("response_rate", 0, submitted, supported=False, note=RESPONSES_UNMEASURED),
            _rate("interview_rate", 0, submitted, supported=False, note=INTERVIEWS_UNMEASURED),
            _rate("rejection_rate", rejected, submitted),
        ],
        average_fit_score=MeasuredAverage(
            column="job_matches.score",
            value=_mean(scores),
            sample_size=len(scores),
            supported=True,
            note=(
                None
                if scores
                else "no posting in this population was ever scored, so there is no "
                "mean to state - an unmeasured average is not a zero"
            ),
        ),
        average_salary=_salary_averages(postings),
        timeline=_timeline(applications),
    )


__all__ = [
    "COUNT_PAGE_SIZE",
    "DEFAULT_TOP",
    "DIMENSIONS",
    "FILTERED_UNSUPPORTED",
    "INTERVIEWS_UNMEASURED",
    "MONEY_QUANTUM",
    "OFFERS_UNMEASURED",
    "RESPONSES_UNMEASURED",
    "STAGE_ORDER",
    "SUBMITTED_STATUSES",
    "UNKNOWN",
    "DimensionGroups",
    "FunnelAnalytics",
    "FunnelStage",
    "GroupCount",
    "get_uow",
    "responses",
    "router",
]
