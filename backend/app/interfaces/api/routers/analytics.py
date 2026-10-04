"""Analytics funnel endpoint (spec §55).

This is deliberately a skeleton: the funnel *shape* the dashboard needs,
not the analytics product. Response rates, interview rates and everything
else that needs history land in Plan 14. What ships here is the part that
can be answered honestly from the rows that exist today, which is why one
stage is reported as unsupported instead of as a zero.

**Stages come from real statuses, or they are not reported.** Each stage
names the table and the exact statuses behind its number. Six of the
seven have both. `filtered` does not, and the reason is structural
rather than a missing feature: `DiscoverJobsUseCase` publishes a
`job.filtered` event for a rejected posting and records a
`search_runs.jobs_filtered_out` counter, but it persists only the
shortlist, so there is no row anywhere holding a filtered-out posting.
`jobs.status = REJECTED` is therefore always empty *by construction*, and
reporting `0` would claim a measurement that was never taken. The stage
is emitted with `supported: false` and `count: null`, so it cannot be
read as a measured zero.

**A count is a count.** No repository on the port has a count method, so
every count walks the candidate's pages to exhaustion: exact at any row
count, one round trip per `COUNT_PAGE_SIZE` rows, and peak memory bounded
by the page size rather than by the total.

**Groupings name their column.** `source`, `company`, `role` and
`location` are four different questions and four different columns; the
payload says which column answered each. Each is a top-N ranking, so a
truncated list says `truncated: true` rather than looking like the whole
distribution. An application whose posting cannot be read is counted
under `unknown` - never dropped, because a dropped row is a total that
does not add up.

Like the dashboard, every read is scoped to the authenticated candidate,
so another candidate's rows read as zero.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any, Final

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, JobId
from app.domain.common.pagination import MAX_PAGE_SIZE, Cursor
from app.domain.common.text_norm import JobStatus
from app.domain.ports import ApplicationRecord, ApplicationStatus, JobRecord
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.routers.deps import Depends_principal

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
                len(application_page.items),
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


__all__ = [
    "COUNT_PAGE_SIZE",
    "DEFAULT_TOP",
    "DIMENSIONS",
    "FILTERED_UNSUPPORTED",
    "STAGE_ORDER",
    "UNKNOWN",
    "DimensionGroups",
    "FunnelAnalytics",
    "FunnelStage",
    "GroupCount",
    "get_uow",
    "router",
]
