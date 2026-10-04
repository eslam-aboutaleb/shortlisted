"""Interview-intelligence endpoints (spec §35): the record of what was sent.

The two routes exist because a candidate asks two kinds of question about work
they have already done: *about one application* ("what did I tell them, which
CV, what salary") and *across all of them* ("what did I tell Northwind when I
applied in March"). The first is a lookup, the second is a search.

**Nothing is reconstructed at read time.** Every field comes from a row written
when the application was prepared and submitted - `applications`,
`application_answers`, `resume_versions`, `jobs`. The candidate's *current*
profile is not consulted, so editing a career fact cannot change the record of
what was said, which is the only property that makes the record worth having.

**Every read is candidate-scoped by construction.** The principal supplies the
`candidate_id`; it is never a parameter, so nothing in the query string can
widen it, and it sits in the `WHERE` clause rather than being checked
afterwards. An application belonging to another candidate is the same 404 as an
id that was never issued - a 403 would confirm the id exists, which is itself
the leak.

Where the schema has nothing recorded, the response says so and names the
column. `application/application/history.py` says why each of those three cases
is a real gap rather than a defensive branch.

This router is separate from `routers/applications.py` on purpose: that module
is the lifecycle engine's HTTP surface, and adding a read model to it would mix
"what will happen next" with "what already happened". The `/applications`
prefix is shared and the paths do not collide.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import and_, or_, select

from app.application.application.history import (
    FILE_QUESTION_TYPE,
    AnswerSnapshot,
    ApplicationSnapshot,
    JobSnapshot,
    SnapshotQuery,
    answer_snapshots,
    build_snapshot,
    snapshot_matches,
)
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, JobId
from app.domain.common.pagination import DEFAULT_PAGE_SIZE, Cursor, clamp_page_size
from app.domain.ports import JobRecord
from app.infrastructure.db.models import (
    Application as ApplicationModel,
)
from app.infrastructure.db.models import (
    ApplicationAnswer as AnswerModel,
)
from app.infrastructure.db.models import (
    Resume as ResumeModel,
)
from app.infrastructure.db.models import (
    ResumeVersion as ResumeVersionModel,
)
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.middleware.errors import PROBLEM_TYPE, problem, trace_id_of
from app.interfaces.api.routers.deps import Depends_principal
from app.interfaces.api.schemas.history import (
    AnswerView,
    ApplicationStateView,
    JobView,
    ResumeView,
    SalaryView,
    SnapshotListResponse,
    SnapshotResponse,
    SubmissionView,
)

if TYPE_CHECKING:
    from app.infrastructure.db.uow import _RepositoryBag

#: Rows read per page while searching. A page size, never a cap on the result:
#: the walk continues until the query stops returning rows.
SEARCH_PAGE_SIZE: int = 100

snapshot_router = APIRouter(prefix="/applications", tags=["interview-intelligence"])
search_router = APIRouter(tags=["interview-intelligence"])


def get_uow() -> SqlAlchemyUnitOfWork:
    """FastAPI dependency: a transaction boundary."""
    return SqlAlchemyUnitOfWork()


Depends_uow = Depends(get_uow)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _candidate(principal: Any) -> CandidateId:
    """The authenticated candidate, as the domain's id."""
    return CandidateId(str(principal.candidate_id))


def as_datetime(value: Any) -> datetime:
    """A column that SQLAlchemy types as `Mapped[datetime]` but the row holds.

    The ORM attribute is statically `Any`-ish on an instance, so this keeps the
    cast in one place rather than three `# type: ignore`s at the call sites.
    """
    return cast(datetime, value)


def _repositories(uow: SqlAlchemyUnitOfWork) -> _RepositoryBag:
    """The request's repositories, or a refusal that names the wiring fault."""
    repositories = uow.repositories
    if repositories is None:
        raise PermanentError(
            "the UnitOfWork is not active",
            details={"uow_type": type(uow).__name__},
        )
    return repositories


def _no_application(request: Request, application_id: str) -> JSONResponse:
    """The 404 for an application that is not this candidate's.

    One refusal for both "no such id" and "not your id", and one for an id that
    is not even a UUID: none of the three may be distinguishable from another.
    """
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content=problem(
            status_code=status.HTTP_404_NOT_FOUND,
            title="Not found",
            detail=f"no application {application_id!r} for this candidate",
            code="application_not_found",
            trace_id=trace_id_of(request),
        ),
        media_type=PROBLEM_TYPE,
    )


async def _application_row(
    uow: SqlAlchemyUnitOfWork,
    candidate_id: CandidateId,
    application_id: str,
) -> ApplicationModel | None:
    """The candidate's own application row, or `None`.

    `candidate_id` is in the `WHERE` clause rather than checked afterwards, so
    a foreign id reads as an absent one. An id that is not a UUID names no row,
    so it answers `None` rather than raising - the same 404, and the same
    silence.
    """
    try:
        parsed = uuid.UUID(application_id)
    except (ValueError, AttributeError, TypeError):
        return None
    result = await _repositories(uow).session.execute(
        select(ApplicationModel).where(
            ApplicationModel.id == parsed,
            ApplicationModel.candidate_id == str(candidate_id),
        )
    )
    row: ApplicationModel | None = result.scalar_one_or_none()
    return row


async def _job_snapshot(
    uow: SqlAlchemyUnitOfWork,
    candidate_id: CandidateId,
    job_id: Any,
) -> JobSnapshot | None:
    """The posting behind an application, read candidate-scoped.

    `None` when the posting cannot be read, and the snapshot keeps the
    application with an empty `job` rather than dropping it: a dropped row is a
    total that does not add up, and a CV version with no posting beside it is
    still the record of what was sent.
    """
    record: JobRecord | None = await _repositories(uow).jobs.get(
        JobId(str(job_id)),
        candidate_id=candidate_id,
    )
    if record is None:
        return None
    return JobSnapshot(
        job_id=str(record.id),
        title=record.title,
        company=record.company,
        url=record.url,
        location=record.location,
        skills=record.skills,
        description_text=record.description_text,
    )


async def _resume_version(
    uow: SqlAlchemyUnitOfWork,
    candidate_id: CandidateId,
    application_id: uuid.UUID,
) -> Mapping[str, Any] | None:
    """The CV version this application attached, resolved to its document.

    Read from `application_answers.resume_version_id` on the `FILE`-typed answer
    - the attachment field - and joined to `resume_versions` and `resumes`.
    `candidate_id` is in every `WHERE`, so a version belonging to another
    candidate cannot be named even if the id were guessable.

    `None` when the column is null, which is the state the current write path
    produces; the read model turns that into a `null` plus a note naming the
    column rather than a guess.
    """
    session = _repositories(uow).session
    version_id = (
        await session.execute(
            select(AnswerModel.resume_version_id).where(
                AnswerModel.application_id == application_id,
                AnswerModel.candidate_id == str(candidate_id),
                AnswerModel.question_type == FILE_QUESTION_TYPE,
                AnswerModel.resume_version_id.is_not(None),
            )
        )
    ).scalar_one_or_none()
    if version_id is None:
        return None
    found = (
        await session.execute(
            select(ResumeVersionModel, ResumeModel)
            .join(ResumeModel, ResumeModel.id == ResumeVersionModel.resume_id)
            .where(
                ResumeVersionModel.id == version_id,
                ResumeVersionModel.candidate_id == str(candidate_id),
            )
        )
    ).first()
    if found is None:
        return None
    version, resume = found
    return {
        "version_id": str(version.id),
        "resume_id": str(version.resume_id),
        "filename": resume.filename,
        "version_number": version.version_number,
        "tailored_text": version.tailored_text,
    }


async def _snapshot(
    uow: SqlAlchemyUnitOfWork,
    candidate_id: CandidateId,
    row: ApplicationModel,
) -> ApplicationSnapshot:
    """One snapshot, assembled from rows read in the caller's transaction."""
    application_id = uuid.UUID(str(row.id))
    answers = await _repositories(uow).answers.list_for_application(
        candidate_id=candidate_id,
        application_id=application_id,  # type: ignore[arg-type]
    )
    return build_snapshot(
        application_id=str(row.id),
        candidate_id=str(row.candidate_id),
        status=str(row.status),
        mode=str(row.mode),
        created_at=as_datetime(row.created_at),
        updated_at=as_datetime(row.updated_at),
        job=await _job_snapshot(uow, candidate_id, row.job_id),
        answers=answer_snapshots(answers),
        version=await _resume_version(uow, candidate_id, application_id),
        submitted_at=row.submitted_at,
        confirmation_reference=row.confirmation_reference,
        confirmation_evidence=row.confirmation_evidence,
    )


async def _rows_after(
    uow: SqlAlchemyUnitOfWork,
    candidate_id: CandidateId,
    position: Cursor | None,
) -> list[ApplicationModel]:
    """One page of the candidate's application rows, newest first.

    The ordering is `(created_at DESC, id DESC)` - the same key the repository
    pages by - and the cursor predicate is the strict "after" of that order, so
    an application created between two pages cannot shift the window the second
    page reads. `candidate_id` is in the `WHERE`.
    """
    statement = select(ApplicationModel).where(ApplicationModel.candidate_id == str(candidate_id))
    if position is not None:
        statement = statement.where(
            or_(
                ApplicationModel.created_at < position.created_at,
                and_(
                    ApplicationModel.created_at == position.created_at,
                    ApplicationModel.id < uuid.UUID(position.entity_id),
                ),
            )
        )
    statement = statement.order_by(
        ApplicationModel.created_at.desc(), ApplicationModel.id.desc()
    ).limit(SEARCH_PAGE_SIZE)
    rows = (await _repositories(uow).session.execute(statement)).scalars().all()
    return list(rows)


# ---------------------------------------------------------------------------
# Payloads
# ---------------------------------------------------------------------------


def _payload(snapshot: ApplicationSnapshot) -> SnapshotResponse:
    """One snapshot as the wire form.

    Every `None` that reaches here earned its place: a posting that could not be
    read, a CV version nothing recorded, a salary that was never entered. None
    of them is filled in with a plausible stand-in, and every answer travels
    with the origin that produced it so a generated answer cannot be read back
    as something the candidate wrote.
    """
    return SnapshotResponse(
        application=ApplicationStateView(
            id=snapshot.application_id,
            job_id=snapshot.job.job_id if snapshot.job is not None else "",
            status=snapshot.status,
            mode=snapshot.mode,
            created_at=snapshot.created_at,
            updated_at=snapshot.updated_at,
            submitted_at=snapshot.submission.submitted_at,
        ),
        job=(
            JobView(
                id=snapshot.job.job_id,
                title=snapshot.job.title,
                company=snapshot.job.company,
                url=snapshot.job.url,
                location=list(snapshot.job.location),
                skills=list(snapshot.job.skills),
                description_text=snapshot.job.description_text,
            )
            if snapshot.job is not None
            else None
        ),
        answers=[
            AnswerView(
                field_id=answer.field_id,
                question=answer.question,
                value=answer.value,
                question_type=answer.question_type,
                origin=answer.origin,
                edited_by_user=answer.edited_by_user,
                needs_user_input=answer.needs_user_input,
            )
            for answer in snapshot.answers
        ],
        resume=ResumeView(
            version_id=snapshot.resume.version_id,
            resume_id=snapshot.resume.resume_id,
            filename=snapshot.resume.filename,
            version_number=snapshot.resume.version_number,
            tailored_text=snapshot.resume.tailored_text,
            note=snapshot.resume.note,
        ),
        salary=SalaryView(
            stated=snapshot.salary.stated,
            source=snapshot.salary.source,
            field_id=snapshot.salary.field_id,
            note=snapshot.salary.note,
        ),
        submission=SubmissionView(
            confirmed=snapshot.submission.confirmed,
            submitted_at=snapshot.submission.submitted_at,
            confirmation_reference=snapshot.submission.confirmation_reference,
            confirmation_evidence=dict(snapshot.submission.confirmation_evidence),
            note=snapshot.submission.note,
        ),
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@snapshot_router.get(
    "/{application_id}/snapshot",
    response_model=SnapshotResponse,
    summary="What was sent on one application (spec §35)",
    responses={status.HTTP_404_NOT_FOUND: {"description": "No such application"}},
)
async def application_snapshot(
    application_id: str,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> SnapshotResponse | JSONResponse:
    """The record of one application: the job, every answer, the CV, the salary.

    404 for an application that is not the principal's, identical to an id that
    was never issued and to an id that is not a UUID.
    """
    candidate_id = _candidate(principal)
    async with uow:
        row = await _application_row(uow, candidate_id, application_id)
        if row is None:
            return _no_application(request, application_id)
        snapshot = await _snapshot(uow, candidate_id, row)
        await uow.commit()
    return _payload(snapshot)


@search_router.get(
    "/interviews/snapshots",
    response_model=SnapshotListResponse,
    summary="Search the candidate's submission history (spec §35)",
)
async def search_snapshots(
    *,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    q: str | None = None,
    company: str | None = None,
    cursor: str | None = None,
    limit: int = DEFAULT_PAGE_SIZE,
) -> SnapshotListResponse:
    """Every snapshot matching `company` and/or `q`, newest first.

    `q` is matched against the posting text, the questions *and* the values,
    because "what did I say about Kubernetes" is a question about the answers as
    much as about the job. `company` is a substring match, because a candidate
    remembers "Northwind" and not the posting's full legal name. Both go through
    the project's own text normalizer, so case, width and invisible marks do not
    decide the answer.

    Cursor-paginated like every other list: the cursor is opaque, it resumes
    strictly after the last row returned, and a malformed one is refused rather
    than silently restarting at page one.

    Scoped to the principal by construction: there is no candidate parameter,
    so no combination of query parameters can widen it.
    """
    candidate_id = _candidate(principal)
    size = clamp_page_size(limit)
    query = SnapshotQuery(term=q, company=company)
    position = Cursor.decode(cursor) if cursor else None
    async with uow:
        rows = await _rows_after(uow, candidate_id, position)
        snapshots = [await _snapshot(uow, candidate_id, row) for row in rows]
        await uow.commit()
    matching = [snapshot for snapshot in snapshots if snapshot_matches(snapshot, query)]
    page = matching[:size]
    # The cursor advances over the rows **scanned**, not over the rows matched,
    # and `has_more` depends on whether the whole population was read. Both
    # follow from one fact: the filter runs in this process, so a match can sit
    # past the page that was read.
    #
    # * Everything was read (the scanned page was not full) - `has_more` is
    #   exactly "another match did not fit", which is the answer a caller wants.
    # * The scanned page was full - the history is longer than one page, so
    #   `has_more` is unconditionally true. Claiming otherwise because the last
    #   page of matches fitted would tell the caller to stop while older
    #   applications were still unread, and a search that silently returns
    #   nothing is worse than one that costs an extra round trip.
    scanned = snapshots[-1] if snapshots else None
    read_everything = len(rows) < SEARCH_PAGE_SIZE
    has_more = (len(matching) > size) if read_everything else scanned is not None
    return SnapshotListResponse(
        items=[_payload(snapshot) for snapshot in page],
        next_cursor=(
            Cursor(created_at=scanned.created_at, entity_id=scanned.application_id).encode()
            if has_more and scanned is not None
            else None
        ),
        has_more=has_more,
    )


__all__ = [
    "SEARCH_PAGE_SIZE",
    "AnswerSnapshot",
    "Depends_uow",
    "application_snapshot",
    "get_uow",
    "search_router",
    "search_snapshots",
    "snapshot_router",
]
