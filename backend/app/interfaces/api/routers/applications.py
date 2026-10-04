"""Application endpoints (spec §30, §31, §44, §45, §53, §54).

The lifecycle these endpoints expose is the one the engine
owns: prepare plans and holds the run it opened, start
continues that run to the review page, pause and resume
carry it through an interrupt, approve records the human's
decision, and submit is the one irreversible act - gated by
mode, checklist and an approval the submit call carries
itself, and guarded against a double submit by the database
itself.

A browser session cannot travel through a stateless API, so
the run lives in the process's `RunRegistry` between calls.
The registry is memory on purpose: a restart loses an open
run, and the checkpoint column - not this dict - is what
makes that cost a re-navigation instead of a re-application.
Every persistence-shaped object (the engine, the state
machine, the checkpoint store) is therefore rebuilt per
request from the request's own UnitOfWork, and only the
browser-side `StartedRun` and its outcome are held.
"""

from __future__ import annotations

import base64
import contextlib
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from app.application.answers.generate import AnswerGenerationService
from app.application.answers.validate import TruthfulnessValidator
from app.application.application.execute import (
    APPLICATION_STATUS_CHANGED,
    BROWSER_MODES,
    ATSResolver,
    BrowserSessionFactory,
    ExecutionRequest,
    FillApplicationUseCase,
    StartApplicationUseCase,
    StartedRun,
    build_execution_engine,
)
from app.application.application.interrupts import (
    ExecutionCheckpoint,
    ExecutionPhase,
    HmacTokenSigner,
    Pause,
    PauseKind,
    ResumeInput,
    TokenSigner,
    mint_resume_token,
)
from app.application.application.planner import (
    ApplicationPlan,
    ApplicationPlanner,
    PlannedField,
)
from app.application.application.runs import (
    RunEntry,
    RunRegistry,
)
from app.application.application.submit import (
    ApprovalDecision,
    Confirmation,
    SubmissionRequest,
    SubmitApplicationUseCase,
)
from app.domain.application.state_machine import (
    TRANSITIONS,
    ApplicationEvent,
    assert_mode_allows_submission,
    next_status,
)
from app.domain.candidate.career import CareerKnowledgeBase
from app.domain.common.clock import (
    Clock,
    IdGenerator,
    SystemClock,
    UuidGenerator,
)
from app.domain.common.errors import PermanentError
from app.domain.common.ids import (
    ApplicationId,
    CandidateId,
    JobId,
    ResumeId,
    SessionId,
)
from app.domain.common.pagination import DEFAULT_PAGE_SIZE, Cursor
from app.domain.job.job import Job
from app.domain.ports import (
    ApplicationRecord,
    ApplicationStatus,
    BrowserSession,
    DomainEvent,
    Event,
    EventBus,
    InterruptReason,
    OperationMode,
    Storage,
)
from app.domain.resume import to_selection_resume
from app.domain.resume.resume import Resume
from app.domain.resume.selection import GeneralStrategy
from app.infrastructure.application.state_machine import (
    ApplicationStateMachineAdapter,
)
from app.infrastructure.ats.generic import GenericATSAdapter
from app.infrastructure.browser.manager import BrowserManagerFactory
from app.infrastructure.browser.session import (
    PlaywrightBrowserSession,
    ResumeLocator,
)
from app.infrastructure.crypto.cipher import (
    AesGcmCipher,
    EnvMasterKeyProvider,
)
from app.infrastructure.db.mappers.answer import (
    ApplicationAnswerRecord,
    origin_to_column,
)
from app.infrastructure.db.mappers.job import record_to_job
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.storage.local import LocalStorage
from app.interfaces.api.middleware.errors import (
    HTTP_422,
    PROBLEM_TYPE,
    problem,
    trace_id_of,
)
from app.interfaces.api.routers.deps import Depends_principal

if TYPE_CHECKING:
    # The repository bag is private to the UoW module, but it is exactly what
    # `Depends(get_uow)` produces, and naming it here is what lets this router
    # be checked against the repositories it calls rather than against `Any`.
    from app.infrastructure.db.uow import _RepositoryBag

router = APIRouter(prefix="/applications", tags=["applications"])

#: How long a screenshot link stays valid.
SCREENSHOT_TTL = timedelta(minutes=5)

#: The version tag and field separator of a screenshot token's payload.
#:
#: The tag is inside the signed bytes, so a token minted by a future payload
#: layout is refused rather than misread. `|` cannot occur in an id, a
#: candidate id or a storage object id, so the payload splits unambiguously
#: and the signature can be checked against the bytes as they arrived.
SCREENSHOT_TOKEN_VERSION = "st1"  # noqa: S105 - a version tag, not a secret
SCREENSHOT_TOKEN_SEPARATOR = "|"  # noqa: S105 - a field separator, not a secret


# ---------------------------------------------------------------------------
# Dependencies
# ---------------------------------------------------------------------------


def get_uow() -> SqlAlchemyUnitOfWork:
    """FastAPI dependency: a transaction boundary."""
    return SqlAlchemyUnitOfWork()


def get_event_bus(request: Request) -> EventBus:
    """FastAPI dependency: the process-wide event bus."""
    return cast(EventBus, request.app.state.event_bus)


def get_clock() -> Clock:
    """FastAPI dependency: the wall clock."""
    return SystemClock()


def get_ids() -> IdGenerator:
    """FastAPI dependency: the id generator."""
    return UuidGenerator()


def get_signer(request: Request) -> TokenSigner:
    """FastAPI dependency: the resume-token signer.

    The master key signs the tokens, on the same rotation
    schedule as every other secret in the process.
    """
    settings = request.app.state.settings
    return HmacTokenSigner(settings.security.master_key.encode())


def get_run_registry(request: Request) -> RunRegistry:
    """FastAPI dependency: the process's open runs."""
    return cast(RunRegistry, request.app.state.run_registry)


def get_ats() -> ATSResolver:
    """FastAPI dependency: the adapter registry.

    Every vendor adapter in the tree is registered, most
    specific host first, behind the generic fallback - so a
    Greenhouse or Workday URL reads its form with that
    vendor's selectors and every other URL still resolves to
    something that can read a form. The vendor list lives in
    `infrastructure/composition.build_ats_registry`, which is
    the one place that could hold a duplicate host claim.
    """
    from app.infrastructure.composition import build_ats_registry

    return build_ats_registry()


def get_storage(request: Request) -> Storage:
    """FastAPI dependency: encrypted local storage."""
    settings = request.app.state.settings
    return LocalStorage(
        root=settings.storage.local_root,
        cipher=AesGcmCipher(EnvMasterKeyProvider(settings.security.master_key)),
    )


Depends_uow = Depends(get_uow)
Depends_event_bus = Depends(get_event_bus)
Depends_clock = Depends(get_clock)
Depends_ids = Depends(get_ids)
Depends_signer = Depends(get_signer)
Depends_run_registry = Depends(get_run_registry)
Depends_storage = Depends(get_storage)


# ---------------------------------------------------------------------------
# Request and response models
# ---------------------------------------------------------------------------


class PrepareRequest(BaseModel):
    """Create an application and its plan."""

    job_id: str
    url: str = ""
    mode: OperationMode = OperationMode.PREPARE_ONLY
    idempotency_key: str
    user_answers: dict[str, str] = Field(default_factory=dict)


class FieldPayload(BaseModel):
    """One planned field, as the review screen renders it."""

    field_id: str
    label: str
    kind: str
    required: bool
    category: str
    answer: str = ""
    origin: str
    confidence: float = 0.0
    evidence_ids: list[str] = Field(default_factory=list)
    resume_id: str | None = None
    options: list[str] = Field(default_factory=list)
    step_index: int = 0
    section: str | None = None
    note: str | None = None


class PlanPayload(BaseModel):
    """A reviewable plan."""

    job_id: str
    application_id: str | None = None
    resume_id: str | None = None
    mode: str
    # The 1-5 complexity score, as a number. It was typed `str | None` and fed
    # `ComplexityEstimate.score`, which is an `int`: Pydantic validates in
    # `__init__` and mypy checks nothing, so every prepare in a browsing mode
    # was a 500 rather than a type error. A number the review screen can sort
    # by is what this field is; a name would go in its own attribute.
    complexity: int | None = None
    warnings: list[str] = Field(default_factory=list)
    fields: list[FieldPayload] = Field(default_factory=list)


class PrepareResponse(BaseModel):
    """The created application and its plan."""

    application_id: str
    status: str
    mode: str
    opened_browser: bool
    plan: PlanPayload


class PausePayload(BaseModel):
    """A run stopped for the candidate."""

    kind: str
    reason: str
    prompt: str
    resume_token: str
    step_index: int
    url: str
    context: dict[str, Any]


class StartResponse(BaseModel):
    """The run's state after a start or a resume."""

    application_id: str
    status: str
    mode: str
    plan: PlanPayload
    checkpoint: dict[str, Any] | None = None
    pause: PausePayload | None = None
    steps_filled: list[int] = Field(default_factory=list)
    fields_filled: list[str] = Field(default_factory=list)
    attachments: list[str] = Field(default_factory=list)
    screenshots: list[str] = Field(default_factory=list)


class ResumeRequest(BaseModel):
    """What the candidate supplied for a pause."""

    token: str
    answers: dict[str, str] = Field(default_factory=dict)
    credential_ref: str | None = None


class AnswerPayload(BaseModel):
    """One persisted answer."""

    id: str
    field_id: str
    question_text: str
    value: str | None = None
    origin: str
    needs_user_input: bool
    edited_by_user: bool


class AnswersResponse(BaseModel):
    """Every persisted answer of one application."""

    application_id: str
    answers: list[AnswerPayload] = Field(default_factory=list)


class PutAnswersRequest(BaseModel):
    """The candidate's own answers, by field id."""

    answers: dict[str, str]


class PatchAnswerRequest(BaseModel):
    """One answer's new value."""

    value: str


class ApproveRequest(BaseModel):
    """The human's decision about a reviewed application."""

    approved: bool
    eeo_legal: str = "skipped"
    notes: str = ""


class ApproveResponse(BaseModel):
    """The recorded decision."""

    application_id: str
    approved: bool
    eeo_legal: str


class TransitionRequest(BaseModel):
    """A status change the candidate asks for, and why.

    `reason` is the candidate's own words, so it is bounded and it is never
    required: `skip` is a decision that needs no justification, while `fail`
    and `retry` say what happened. It travels on the `application.status_changed`
    event rather than into a column, because the schema has nowhere to put a
    reason for a status other than `BLOCKED` - and a failure reason stored in
    `blocked_reason` would be a lie the dashboard would render.
    """

    reason: str = Field(default="", max_length=500)


class TransitionResponse(BaseModel):
    """The status after the request, and whether this call changed it.

    `changed: false` is the idempotent answer: the application was already in
    the status this request asks for, so the state machine was not consulted
    and nothing was written. It is a real answer rather than an error, because a
    double-clicked "Mark as failed" is a client asking the same question twice.
    """

    application_id: str
    status: str
    previous_status: str
    event: str
    attempt: int
    changed: bool
    reason: str = ""


class SubmitRequest(BaseModel):
    """The submit call: the decision travels with it."""

    approval: ApproveRequest | None = None
    resume_id: str | None = None


class ConfirmationPayload(BaseModel):
    """The proof a vendor received the application."""

    url: str
    captured_at: datetime
    text: str
    screenshot: str


class SubmitResponse(BaseModel):
    """What the submission produced."""

    application_id: str
    status: str
    submitted: bool
    duplicate: bool = False
    confirmation: ConfirmationPayload | None = None


class ScreenshotResponse(BaseModel):
    """A time-limited, signed link to the run's latest screenshot, and when it stops working.

    `screenshot` is a capability this process issued, not a handle: it is
    refused once it expires, once it is tampered with, and to any candidate
    other than the one it was minted for.
    """

    application_id: str
    screenshot: str | None = None
    expires_at: datetime | None = None


class ApplicationSummary(BaseModel):
    """One application in a list: what a funnel row needs, not the whole run."""

    id: str
    job_id: str
    status: str
    mode: str
    attempt: int
    created_at: datetime
    updated_at: datetime
    blocked_reason: str | None = None


class ApplicationListResponse(BaseModel):
    """One page of the candidate's applications, newest first."""

    items: list[ApplicationSummary] = Field(default_factory=list)
    next_cursor: str | None = None
    has_more: bool = False


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _not_found(request: Request, code: str, detail: str) -> JSONResponse:
    """A problem+json 404."""
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content=problem(
            status_code=status.HTTP_404_NOT_FOUND,
            title="Not found",
            detail=detail,
            code=code,
            trace_id=trace_id_of(request),
        ),
        media_type=PROBLEM_TYPE,
    )


def _no_application(request: Request, application_id: str) -> JSONResponse:
    """The 404 every endpoint answers with for an application that is not the candidate's.

    One refusal for both "no such id" and "not your id": an application
    belonging to another candidate must not be distinguishable from one that
    was never created.
    """
    return _not_found(
        request,
        "application_not_found",
        f"no application {application_id!r} for this candidate",
    )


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
        raise PermanentError(
            "the Unit ofWork is not active",
            details={"uow_type": type(uow).__name__},
        )
    return repositories


async def _job(uow: SqlAlchemyUnitOfWork, candidate_id: CandidateId, job_id: str) -> Job:
    """The candidate's job, or a `PermanentError` naming it."""
    record = await _repositories(uow).jobs.get(JobId(job_id), candidate_id=candidate_id)
    if record is None:
        raise PermanentError(
            "the job does not exist for this candidate",
            details={"job_id": job_id},
        )
    return record_to_job(record)


async def _record(
    uow: SqlAlchemyUnitOfWork,
    candidate_id: CandidateId,
    application_id: str,
) -> ApplicationRecord | None:
    """The candidate's application, or None.

    None covers both "no such application" and "not yours", and the caller
    answers with the same 404 either way: an id belonging to another candidate
    must not be distinguishable from an id that was never issued.
    """
    return await _repositories(uow).applications.get(
        ApplicationId(application_id), candidate_id=candidate_id
    )


async def _planner(
    *,
    uow: SqlAlchemyUnitOfWork,
    request: Request,
    job: Job,
    candidate_id: CandidateId,
) -> ApplicationPlanner:
    """The planner for one job, from the candidate's own data.

    The knowledge base is assembled from the candidate's
    profile and career facts - never the whole CV - and
    the resume selection is the deterministic strategy,
    so a plan does not depend on an embedding model
    being configured.
    """
    repositories = _repositories(uow)
    llm = request.app.state.llm
    profile = await repositories.candidate_profiles.get(candidate_id)
    facts = await repositories.career_facts.list_for_candidate(candidate_id=candidate_id)
    knowledge = CareerKnowledgeBase(
        candidate_id=candidate_id,
        facts=tuple(facts),
        profile=profile,
    )
    return ApplicationPlanner(
        answers=AnswerGenerationService(
            llm=llm,
            knowledge=knowledge,
            profile=profile,
            job_title=job.title,
            job_description=job.description,
        ),
        validator=TruthfulnessValidator(llm, knowledge),
        resume_selection=GeneralStrategy(),
    )


def _resume_locator(owner: CandidateId) -> ResumeLocator:
    """Resolve a stored resume to its storage object id.

    Opens its own transaction per call: the locator outlives
    the request that built it, because the run it serves does.
    """

    async def locate(resume_id: ResumeId) -> str:
        async with SqlAlchemyUnitOfWork() as uow:
            document = await _repositories(uow).resumes.get(resume_id, candidate_id=owner)
            if document is None:
                raise PermanentError(
                    "the resume does not exist",
                    details={"resume_id": str(resume_id)},
                )
            return document.storage_object_id

    return locate


def _session_factory(
    request: Request,
    *,
    target_host: str,
    owner: CandidateId,
) -> BrowserSessionFactory:
    """A `BrowserSessionFactory` bound to one target host."""
    settings = request.app.state.settings
    manager_factory = BrowserManagerFactory(settings=settings.browser)
    adapter = GenericATSAdapter()
    storage = get_storage(request)
    resume_locator = _resume_locator(owner)
    ids = UuidGenerator()

    class _Factory:
        async def open(self) -> BrowserSession:
            return PlaywrightBrowserSession(
                manager_factory=manager_factory,
                settings=settings.browser,
                adapter=adapter,
                storage=storage,
                resume_locator=resume_locator,
                owner=owner,
                target_host=target_host,
                session_id=SessionId(ids.new_id()),
            )

    return _Factory()


async def _engine(
    *,
    uow: SqlAlchemyUnitOfWork,
    request: Request,
    job: Job,
    candidate_id: CandidateId,
    target_host: str,
) -> Any:
    """The execution engine, wired to this request's transaction.

    Typed as `Any` for one reason: the engine's class is private to
    `execute.py`, and naming it here would make this module part of a
    refactor of that one. Both use cases it is handed to are typed, so
    nothing untyped is reachable from here.
    """
    repositories = _repositories(uow)
    return build_execution_engine(
        planner=await _planner(
            uow=uow,
            request=request,
            job=job,
            candidate_id=candidate_id,
        ),
        sessions=_session_factory(request, target_host=target_host, owner=candidate_id),
        ats=get_ats(),
        state_machine=ApplicationStateMachineAdapter(repositories.applications),
        events=get_event_bus(request),
        checkpoints=_CheckpointStore(uow),
        clock=get_clock(),
        ids=get_ids(),
        signer=get_signer(request),
        credentials=None,
    )


def _execution_request(
    *,
    record: ApplicationRecord,
    job: Job,
    ids: IdGenerator,
    resumes: tuple[Resume, ...],
    user_answers: Mapping[str, str],
    url: str,
    resume: ResumeInput | None = None,
) -> ExecutionRequest:
    """The engine's request for one run."""
    return ExecutionRequest(
        application_id=record.id,
        candidate_id=record.candidate_id,
        job_id=record.job_id,
        session_id=SessionId(ids.new_id()),
        job=job,
        url=url,
        mode=record.mode,
        status=record.status,
        resumes=resumes,
        user_answers=dict(user_answers),
        resume=resume,
    )


async def _resumes(uow: SqlAlchemyUnitOfWork, candidate_id: CandidateId) -> tuple[Resume, ...]:
    """The candidate's selectable resumes."""
    documents = await _repositories(uow).resumes.list_for_candidate(candidate_id=candidate_id)
    return tuple(to_selection_resume(document) for document in documents)


async def _user_answers(
    uow: SqlAlchemyUnitOfWork,
    candidate_id: CandidateId,
    application_id: ApplicationId,
) -> dict[str, str]:
    """The answers the candidate typed, by field id."""
    rows = await _repositories(uow).answers.list_for_application(
        candidate_id=candidate_id,
        application_id=application_id,
    )
    return {row.field_id: row.value for row in rows if row.edited_by_user and row.value}


async def _answer_rows(
    uow: SqlAlchemyUnitOfWork,
    candidate_id: CandidateId,
    application_id: ApplicationId,
) -> tuple[ApplicationAnswerRecord, ...]:
    """Every persisted answer of one application, in field order."""
    return await _repositories(uow).answers.list_for_application(
        candidate_id=candidate_id,
        application_id=application_id,
    )


async def _persist_plan(
    uow: SqlAlchemyUnitOfWork,
    *,
    record: ApplicationRecord,
    plan: ApplicationPlan,
    ids: IdGenerator,
) -> None:
    """Record the plan's fields as the application's answers.

    One row per field, replaced on every re-plan, so the
    review screen and the answer endpoints show the current
    plan and not its history.
    """
    answers = _repositories(uow).answers
    for planned in plan.fields:
        await answers.upsert(
            ApplicationAnswerRecord(
                id=ids.new_id(),
                candidate_id=str(record.candidate_id),
                application_id=str(record.id),
                field_id=planned.field_id,
                question_text=planned.label,
                question_type=planned.kind.value,
                value=planned.answer or None,
                origin=origin_to_column(planned.origin.value),
                confidence=planned.confidence or None,
                needs_user_input=planned.needs_user,
                edited_by_user=False,
            )
        )


def _field_payload(field: PlannedField) -> FieldPayload:
    """One planned field, as the review screen renders it."""
    return FieldPayload(
        field_id=field.field_id,
        label=field.label,
        kind=field.kind.value,
        required=field.required,
        category=field.category.value,
        answer=field.answer,
        origin=field.origin.value,
        confidence=field.confidence,
        evidence_ids=list(field.evidence_ids),
        resume_id=(str(field.resume_id) if field.resume_id is not None else None),
        options=list(field.options),
        step_index=field.step_index,
        section=field.section,
        note=field.note,
    )


def _plan_payload(plan: ApplicationPlan) -> PlanPayload:
    """A plan, as the API sees it."""
    return PlanPayload(
        job_id=str(plan.job_id),
        application_id=(str(plan.application_id) if plan.application_id is not None else None),
        resume_id=(str(plan.resume_id) if plan.resume_id is not None else None),
        mode=plan.mode.value,
        complexity=(plan.complexity.score if plan.complexity is not None else None),
        warnings=list(plan.warnings),
        fields=[_field_payload(field) for field in plan.fields],
    )


def _pause_payload(pause: Pause) -> PausePayload:
    """A pause, as the review screen renders it.

    The context is the pause's own safe dictionary: field
    ids and question labels, never an answer, a code or a
    password.
    """
    return PausePayload(
        kind=pause.kind.value,
        reason=pause.reason.value,
        prompt=pause.prompt,
        resume_token=pause.resume_token,
        step_index=pause.step_index,
        url=pause.url,
        context=pause.context,
    )


def _confirmation_payload(confirmation: Confirmation) -> ConfirmationPayload:
    """The proof of a submission, as the API sees it."""
    return ConfirmationPayload(
        url=confirmation.url,
        captured_at=confirmation.captured_at,
        text=confirmation.text,
        screenshot=confirmation.screenshot,
    )


def _host_of(url: str) -> str:
    """The host a URL names, or '' when it names none."""
    return urlparse(url or "").hostname or ""


def _start_response(record: ApplicationRecord, entry: RunEntry | None) -> StartResponse:
    """The run's state, as the start endpoint returns it."""
    outcome = entry.outcome if entry is not None else None
    plan = outcome.plan if outcome is not None else None
    pause = _pause_of(entry) if entry is not None else None
    return StartResponse(
        application_id=str(record.id),
        status=(outcome.status if outcome is not None else record.status).value,
        mode=record.mode.value,
        plan=_plan_payload(plan) if plan is not None else _empty_plan(record),
        checkpoint=(outcome.checkpoint.to_payload() if outcome is not None else None),
        pause=_pause_payload(pause) if pause is not None else None,
        steps_filled=list(outcome.steps_filled) if outcome is not None else [],
        fields_filled=list(outcome.fields_filled) if outcome is not None else [],
        attachments=[str(resume_id) for resume_id in outcome.attachments]
        if outcome is not None
        else [],
        screenshots=list(outcome.screenshots) if outcome is not None else [],
    )


def _empty_plan(record: ApplicationRecord) -> PlanPayload:
    """The plan shape of an application that has not planned yet."""
    return PlanPayload(
        job_id=str(record.job_id),
        application_id=str(record.id),
        mode=record.mode.value,
        complexity=None,
        warnings=[],
        fields=[],
    )


def _answers_response(
    record: ApplicationRecord, rows: tuple[ApplicationAnswerRecord, ...]
) -> AnswersResponse:
    """The persisted answers, as the API sees them."""
    return AnswersResponse(
        application_id=str(record.id),
        answers=[
            AnswerPayload(
                id=row.id,
                field_id=row.field_id,
                question_text=row.question_text,
                value=row.value,
                origin=row.origin,
                needs_user_input=row.needs_user_input,
                edited_by_user=row.edited_by_user,
            )
            for row in rows
        ],
    )


def _answer_payload(row: ApplicationAnswerRecord) -> AnswerPayload:
    """One persisted answer, as the API sees it."""
    return AnswerPayload(
        id=row.id,
        field_id=row.field_id,
        question_text=row.question_text,
        value=row.value,
        origin=row.origin,
        needs_user_input=row.needs_user_input,
        edited_by_user=row.edited_by_user,
    )


def _pause_of(entry: RunEntry) -> Pause | None:
    """The pause a resume would be answering, if the run is stopped.

    A pause the candidate asked for outranks one the engine detected: its
    token is the token `/resume` was handed, and the engine verifies the
    token against the pause it is given, so the two have to be the same
    object or an honest resume is refused. A detected pause from a later
    fill outranks the one the start reported, because it is the later
    position.
    """
    if entry.pause is not None:
        return entry.pause
    outcome = entry.outcome
    if outcome is not None and outcome.pause is not None:
        return outcome.pause
    return entry.run.pause


#: What a manual `/pause` is, in the vocabulary the rest of the system speaks.
#:
#: Surfacing the window asks the candidate to do by hand the one thing
#: automation may not: sign in to the site the run is standing on. That is
#: `LOGIN_REQUIRED`, whose prompt already says "in the browser window, then
#: resume" - the window is exactly what this endpoint promoted. It is
#: `NEEDS_INPUT` rather than `ACCOUNT_CREATION_REQUIRED` because nothing is
#: being created: a value only the candidate has is being given. `interrupts`
#: states the rule - there is no third vocabulary - so these are the two
#: members that are true, not the two that read nicest.
MANUAL_PAUSE_KIND = PauseKind.NEEDS_INPUT
MANUAL_PAUSE_REASON = InterruptReason.LOGIN_REQUIRED

MANUAL_PAUSE_PROMPT = (
    "The run is waiting on you in the browser window: sign in to the site, or "
    "clear whatever it is asking for, then resume this application."
)


def _manual_pause(
    record: ApplicationRecord,
    entry: RunEntry,
    *,
    candidate_id: CandidateId,
    signer: TokenSigner,
    ids: IdGenerator,
    clock: Clock,
) -> Pause:
    """The pause a `/pause` call mints, with a token `/resume` will accept.

    The token comes from `interrupts.mint_resume_token`, the same mint every
    engine-detected pause uses, so there is one signature scheme and one
    verification: a manual pause is not a weaker kind of pause.
    """
    checkpoint: ExecutionCheckpoint = replace(
        entry.run.checkpoint,
        phase=ExecutionPhase.PAUSED,
    )
    return Pause(
        kind=MANUAL_PAUSE_KIND,
        reason=MANUAL_PAUSE_REASON,
        application_id=record.id,
        candidate_id=candidate_id,
        job_id=record.job_id,
        prompt=MANUAL_PAUSE_PROMPT,
        checkpoint=checkpoint,
        token=mint_resume_token(
            application_id=record.id,
            session_id=checkpoint.session_id,
            step_index=checkpoint.step_index,
            reason=MANUAL_PAUSE_REASON,
            signer=signer,
            ids=ids,
            clock=clock,
        ),
        created_at=clock.now(),
        field_ids=tuple(control.field_id for control in entry.run.form.fields),
    )


def _approval_of(body: SubmitRequest) -> ApprovalDecision:
    """The approval the submit call carries itself, or a refusal.

    Only the body counts. A decision recorded earlier by `/approve` is a
    decision somebody made about a review, and a submit that cannot show its
    own decision is not authorised by it: an approval is an act, not a state.
    A body with no decision becomes an explicit refusal, which the
    submission controller raises as a question for the human rather than
    treating as consent.
    """
    if body.approval is None:
        return ApprovalDecision(approved=False)
    return ApprovalDecision(
        approved=body.approval.approved,
        eeo_legal=body.approval.eeo_legal,
        notes=body.approval.notes,
    )


class _CheckpointStore:
    """The checkpoint store of one request.

    The SQL store writes the `browser_sessions` row through
    the request's own transaction, so a checkpoint a run
    records is committed with the rest of the request's
    work - never on its own.
    """

    def __init__(self, uow: SqlAlchemyUnitOfWork) -> None:
        from app.infrastructure.browser.checkpoint_store import (
            SqlSessionCheckpointStore,
        )

        self._inner = SqlSessionCheckpointStore(uow.session)

    async def save(self, checkpoint: Any) -> None:
        await self._inner.save(checkpoint)

    async def load(
        self,
        *,
        application_id: ApplicationId,
        session_id: SessionId,
    ) -> Any:
        return await self._inner.load(
            application_id=application_id,
            session_id=session_id,
        )


async def _close_quietly(run: StartedRun | None) -> None:
    """Close a browser this request opened and is about to abandon.

    The shutdown sweep only runs when the process exits, and a session the
    engine opened *during* a request is not in the registry yet - so if the
    request fails after that point, nothing else will ever close it and the
    Chromium process outlives the call that leaked it.
    """
    if run is None:
        return
    with contextlib.suppress(Exception):
        await run.session.close()


# ---------------------------------------------------------------------------
# Screenshot capability
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _ScreenshotGrant:
    """What a verified screenshot token authorises."""

    application_id: ApplicationId
    candidate_id: CandidateId
    object_id: str
    expires_at: datetime


def _screenshot_token(
    *,
    application_id: ApplicationId,
    candidate_id: CandidateId,
    object_id: str,
    expires_at: datetime,
    signer: TokenSigner,
) -> str:
    """Mint the capability a screenshot URL carries.

    The signature covers the whole grant - which application, which
    candidate, which stored object, until when - so a link cannot be edited
    into a different screenshot, a different candidate's screenshot, or one
    that never expires, without the signature no longer verifying. It is the
    process's own `HmacTokenSigner`, the same one resume tokens use, so
    there is one key and one verification in this module.
    """
    payload = SCREENSHOT_TOKEN_SEPARATOR.join(
        (
            SCREENSHOT_TOKEN_VERSION,
            str(application_id),
            str(candidate_id),
            object_id,
            str(int(expires_at.timestamp())),
        )
    ).encode()
    encoded = base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")
    return f"{encoded}.{signer.sign(payload)}"


def _refuse_link(detail: str) -> PermanentError:
    """The refusal a screenshot link earns by being bad, stale or foreign.

    One error for all of them on purpose: telling a caller *which* check
    failed tells them how the token is built.
    """
    return PermanentError(
        "this screenshot link is not valid",
        details={"reason": detail},
    )


def _read_screenshot_grant(token: str, *, signer: TokenSigner) -> _ScreenshotGrant:
    """Verify a screenshot token and return what it grants, or refuse it.

    The signature is checked against the bytes as they arrived, in constant
    time, before the payload is parsed - so a token is never interpreted on
    the strength of a signature that has not been verified.
    """
    parts = token.split(".")
    if len(parts) != 2:
        raise _refuse_link("malformed")
    encoded, signature = parts
    try:
        payload = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
    except ValueError as exc:
        raise _refuse_link("malformed") from exc
    if not signer.verify(payload, signature):
        raise _refuse_link("not issued by this process")
    try:
        fields = payload.decode("utf-8").split(SCREENSHOT_TOKEN_SEPARATOR)
    except UnicodeDecodeError as exc:
        raise _refuse_link("malformed") from exc
    if len(fields) != 5 or fields[0] != SCREENSHOT_TOKEN_VERSION:
        raise _refuse_link("malformed")
    _, application_id, candidate_id, object_id, expires = fields
    try:
        expires_at = datetime.fromtimestamp(int(expires), tz=UTC)
    except (OverflowError, OSError, ValueError) as exc:
        raise _refuse_link("malformed") from exc
    return _ScreenshotGrant(
        application_id=ApplicationId(application_id),
        candidate_id=CandidateId(candidate_id),
        object_id=object_id,
        expires_at=expires_at,
    )


#: Image content types by magic number.
#:
#: Read from the stored bytes, never from anything the link claims: the
#: endpoint must not be talked into serving a stored object under a type it
#: is not, and an unrecognised object is served as bytes rather than guessed at.
_IMAGE_TYPES: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


def _content_type_of(data: bytes) -> str:
    for magic, content_type in _IMAGE_TYPES:
        if data.startswith(magic):
            return content_type
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "application/octet-stream"


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.post(
    "/prepare",
    response_model=PrepareResponse,
    summary="Create an application and its plan",
)
async def prepare_application(
    body: PrepareRequest,
    *,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    request: Request,
    ids: IdGenerator = Depends_ids,
    clock: Clock = Depends_clock,
    registry: RunRegistry = Depends_run_registry,
) -> PrepareResponse:
    """Create the application record and plan it (spec §26, §30, §45).

    The record is created in the requested mode, and the
    engine plans from the job's application URL. A
    `PREPARE_ONLY` run plans without a browser; the
    browsing modes open one, extract the form, and stop -
    filling is the start endpoint's job.

    The browser the engine opened is handed to the registry
    before this call returns. Two reasons, and the second is
    the expensive one: the start endpoint continues *that*
    run instead of opening a second browser and navigating
    the form again, and a session nothing holds is a
    Chromium process nothing will ever close. If the request
    fails after the engine opened it, it is closed here
    rather than left to the shutdown sweep, which only runs
    when the process exits.

    The idempotency key is the dedup key, so a retried call
    returns the application the first call made rather than
    planning a second one: a client that times out and
    retries must not end up with two applications and two
    browser sessions for one job.
    """
    candidate_id = _candidate(principal)
    async with uow:
        job = await _job(uow, candidate_id, body.job_id)
        replayed = await _repositories(uow).applications.get_by_idempotency_key(
            candidate_id=candidate_id, idempotency_key=body.idempotency_key
        )
        if replayed is not None:
            return await _replayed(uow, replayed, candidate_id, job, registry)
        now = clock.now()
        record = ApplicationRecord(
            id=ApplicationId(ids.new_id()),
            candidate_id=candidate_id,
            job_id=job.id,
            status=ApplicationStatus.DISCOVERED,
            mode=body.mode,
            idempotency_key=body.idempotency_key,
            attempt=1,
            submission_token=ids.new_id(),
            created_at=now,
            updated_at=now,
        )
        await _repositories(uow).applications.create(record)
        engine = await _engine(
            uow=uow,
            request=request,
            job=job,
            candidate_id=candidate_id,
            target_host=_host_of(body.url or job.apply_url or ""),
        )
        outcome = await StartApplicationUseCase(engine).execute(
            _execution_request(
                record=record,
                job=job,
                ids=ids,
                resumes=await _resumes(uow, candidate_id),
                user_answers=body.user_answers,
                url=body.url or job.apply_url or "",
            )
        )
        try:
            await _persist_plan(uow, record=record, plan=outcome.plan, ids=ids)
            await uow.commit()
        except BaseException:
            await _close_quietly(outcome.run)
            raise
        if outcome.run is not None:
            registry.put(record.id, RunEntry(run=outcome.run))
        return PrepareResponse(
            application_id=str(record.id),
            status=outcome.status.value,
            mode=outcome.mode.value,
            opened_browser=outcome.opened_browser,
            plan=_plan_payload(outcome.plan),
        )


async def _replayed(
    uow: SqlAlchemyUnitOfWork,
    record: ApplicationRecord,
    candidate_id: CandidateId,
    job: Job,
    registry: RunRegistry,
) -> PrepareResponse:
    """The response a repeated prepare gives: the application, as it now is.

    No planning and no browser: the first call did that, and doing it twice
    would open a second session and overwrite the plan the candidate may
    already have reviewed. A run the process still holds contributes the
    outcome it produced, so a replay right after the original answers with
    the same plan rather than a thinner one.

    A retry naming a *different* job is refused rather than answered: it is
    a different request wearing a used key, and answering it would hand
    back an application for a job the caller did not ask about.
    """
    if str(record.job_id) != str(job.id):
        raise PermanentError(
            "this idempotency key was already used for a different job",
            details={
                "idempotency_key": record.idempotency_key,
                "application_id": str(record.id),
                "job_id": str(record.job_id),
                "requested_job_id": str(job.id),
            },
        )
    rows = await _answer_rows(uow, candidate_id, record.id)
    entry = registry.get(record.id)
    outcome = entry.outcome if entry is not None else None
    await uow.commit()
    return PrepareResponse(
        application_id=str(record.id),
        status=record.status.value,
        mode=record.mode.value,
        opened_browser=False,
        plan=(
            _plan_payload(outcome.plan) if outcome is not None else _plan_from_rows(record, rows)
        ),
    )


@router.get(
    "",
    response_model=ApplicationListResponse,
    summary="List the candidate's applications",
)
async def list_applications(
    *,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    cursor: str | None = None,
    limit: int = DEFAULT_PAGE_SIZE,
) -> ApplicationListResponse:
    """One page of the candidate's applications, newest first.

    Scoped to the principal: there is no id to guess and no parameter that
    could widen it. The cursor is the repository's, so an application created
    between two pages cannot shift the window the second page reads.
    """
    candidate_id = _candidate(principal)
    async with uow:
        page = await _repositories(uow).applications.list_by_status(
            candidate_id=candidate_id,
            status=None,
            cursor=Cursor.decode(cursor) if cursor else None,
            limit=limit,
        )
        await uow.commit()
    return ApplicationListResponse(
        items=[_summary(record) for record in page.items],
        next_cursor=page.next_cursor,
        has_more=page.has_more,
    )


def _summary(record: ApplicationRecord) -> ApplicationSummary:
    """One application, as a funnel row."""
    return ApplicationSummary(
        id=str(record.id),
        job_id=str(record.job_id),
        status=record.status.value,
        mode=record.mode.value,
        attempt=record.attempt,
        created_at=record.created_at,
        updated_at=record.updated_at,
        blocked_reason=record.blocked_reason,
    )


@router.get(
    "/{application_id}",
    response_model=StartResponse,
    summary="Fetch one application",
    responses={status.HTTP_404_NOT_FOUND: {"description": "No such application"}},
)
async def get_application(
    application_id: str,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    registry: RunRegistry = Depends_run_registry,
) -> StartResponse | JSONResponse:
    """The application, its plan and its checkpoint.

    The plan is the one the last run persisted; the
    checkpoint is the held run's position, so a client
    that lost its run can still see where it stopped.
    """
    candidate_id = _candidate(principal)
    async with uow:
        record = await _record(uow, candidate_id, application_id)
        if record is None:
            return _no_application(request, application_id)
        rows = await _answer_rows(uow, candidate_id, record.id)
        entry = registry.get(record.id)
        await uow.commit()
    outcome = entry.outcome if entry is not None else None
    pause = _pause_of(entry) if entry is not None else None
    return StartResponse(
        application_id=str(record.id),
        status=record.status.value,
        mode=record.mode.value,
        plan=(
            _plan_payload(outcome.plan) if outcome is not None else _plan_from_rows(record, rows)
        ),
        checkpoint=(
            outcome.checkpoint.to_payload()
            if outcome is not None
            else (entry.run.checkpoint.to_payload() if entry is not None else None)
        ),
        pause=_pause_payload(pause) if pause is not None else None,
        steps_filled=list(outcome.steps_filled) if outcome is not None else [],
        fields_filled=list(outcome.fields_filled) if outcome is not None else [],
        attachments=(
            [str(resume_id) for resume_id in outcome.attachments] if outcome is not None else []
        ),
        screenshots=list(outcome.screenshots) if outcome is not None else [],
    )


@router.post(
    "/{application_id}/start",
    response_model=StartResponse,
    summary="Open the application form and fill it",
    responses={status.HTTP_404_NOT_FOUND: {"description": "No such application"}},
)
async def start_application(
    application_id: str,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    ids: IdGenerator = Depends_ids,
    registry: RunRegistry = Depends_run_registry,
) -> StartResponse | JSONResponse:
    """Start the run and fill the form to the review page.

    A run the process still holds is reused; one that a
    restart lost is opened again from the job's application
    URL. The walk stops at the review page in every mode -
    no endpoint fills past review, and only the submit
    endpoint may click the submit control.
    """
    candidate_id = _candidate(principal)
    async with uow:
        record = await _record(uow, candidate_id, application_id)
        if record is None:
            return _no_application(request, application_id)
        job = await _job(uow, candidate_id, str(record.job_id))
        entry = registry.get(record.id)
        engine = await _engine(
            uow=uow,
            request=request,
            job=job,
            candidate_id=candidate_id,
            target_host=_host_of(job.apply_url or ""),
        )
        if entry is None:
            started = await StartApplicationUseCase(engine).execute(
                _execution_request(
                    record=record,
                    job=job,
                    ids=ids,
                    resumes=await _resumes(uow, candidate_id),
                    user_answers=await _user_answers(uow, candidate_id, record.id),
                    url=job.apply_url or "",
                )
            )
            if started.run is not None:
                entry = RunEntry(run=started.run)
                registry.put(record.id, entry)
        if (
            entry is None
            or entry.outcome is not None
            or entry.pause is not None
            or record.mode not in BROWSER_MODES
        ):
            await uow.commit()
            return _start_response(record, entry)
        filled = await FillApplicationUseCase(engine).execute(
            _execution_request(
                record=record,
                job=job,
                ids=ids,
                resumes=await _resumes(uow, candidate_id),
                user_answers=await _user_answers(uow, candidate_id, record.id),
                url=job.apply_url or "",
            ),
            run=entry.run,
        )
        entry.outcome = filled
        await _persist_plan(uow, record=record, plan=filled.plan, ids=ids)
        await uow.commit()
        return _start_response(record, entry)


@router.post(
    "/{application_id}/pause",
    response_model=PausePayload,
    summary="Surface the browser window for the candidate",
    responses={status.HTTP_404_NOT_FOUND: {"description": "No such application"}},
)
async def pause_application(
    application_id: str,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    ids: IdGenerator = Depends_ids,
    signer: TokenSigner = Depends_signer,
    clock: Clock = Depends_clock,
    registry: RunRegistry = Depends_run_registry,
) -> PausePayload | JSONResponse:
    """Surface the run's browser to a visible window and mint its resume token.

    The candidate solves the interrupt by hand in the window the agent
    surfaces. The agent never solves it, and never looks away: the next
    call is the resume, and that resume is authorised by a token minted
    here - the same mint, over the same signature, that every
    engine-detected pause uses, so the two kinds of pause are the same kind
    of thing.

    A run the engine already paused reports *that* pause rather than a
    second one. Minting over the top of it would hand out a token for a
    pause the resume would not verify against, which is exactly the failure
    this endpoint is meant not to have.

    The vocabulary is `PauseKind` and `InterruptReason`, because there is no
    third one: a client that cannot map the value onto a screen has nothing
    to render.
    """
    candidate_id = _candidate(principal)
    async with uow:
        record = await _record(uow, candidate_id, application_id)
        if record is None:
            return _no_application(request, application_id)
        entry = registry.get(record.id)
        if entry is None:
            raise PermanentError(
                "the application has no open run to pause",
                details={"application_id": application_id},
            )
        await entry.run.session.promote_to_headed()
        outstanding = _pause_of(entry)
        if outstanding is None:
            outstanding = _manual_pause(
                record,
                entry,
                candidate_id=candidate_id,
                signer=signer,
                ids=ids,
                clock=clock,
            )
            entry.pause = outstanding
        await uow.commit()
        return _pause_payload(outstanding)


@router.post(
    "/{application_id}/resume",
    response_model=StartResponse,
    summary="Resume a paused run",
    responses={status.HTTP_404_NOT_FOUND: {"description": "No such application"}},
)
async def resume_application(
    application_id: str,
    body: ResumeRequest,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    ids: IdGenerator = Depends_ids,
    registry: RunRegistry = Depends_run_registry,
) -> StartResponse | JSONResponse:
    """Continue a paused run from its checkpoint.

    The pause's own token authorises the resume, and the
    answers travel by field id. The run continues from the
    checkpoint - never from the first page - so a resumed
    step cannot re-fill what it already filled.
    """
    candidate_id = _candidate(principal)
    async with uow:
        record = await _record(uow, candidate_id, application_id)
        if record is None:
            return _no_application(request, application_id)
        entry = registry.get(record.id)
        if entry is None:
            raise PermanentError(
                "the application has no open run to resume",
                details={"application_id": application_id},
            )
        job = await _job(uow, candidate_id, str(record.job_id))
        engine = await _engine(
            uow=uow,
            request=request,
            job=job,
            candidate_id=candidate_id,
            target_host=_host_of(entry.run.checkpoint.url),
        )
        persisted = await _user_answers(uow, candidate_id, record.id)
        filled = await FillApplicationUseCase(engine).execute(
            _execution_request(
                record=record,
                job=job,
                ids=ids,
                resumes=await _resumes(uow, candidate_id),
                user_answers={**persisted, **body.answers},
                url=entry.run.checkpoint.url,
                resume=ResumeInput(
                    token=body.token,
                    answers=body.answers,
                    credential_ref=body.credential_ref,
                ),
            ),
            run=entry.run,
            pause=_pause_of(entry),
        )
        entry.outcome = filled
        # The pause this resume answered is spent: a later resume must be
        # authorised by whatever pause the run has stopped at *now*, not by a
        # token for a wall the candidate already cleared.
        entry.pause = None
        await _persist_plan(uow, record=record, plan=filled.plan, ids=ids)
        await uow.commit()
        return _start_response(record, entry)


@router.get(
    "/{application_id}/answers",
    response_model=AnswersResponse,
    summary="List the application's answers",
    responses={status.HTTP_404_NOT_FOUND: {"description": "No such application"}},
)
async def list_answers(
    application_id: str,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> AnswersResponse | JSONResponse:
    """Every persisted answer of the application."""
    candidate_id = _candidate(principal)
    async with uow:
        record = await _record(uow, candidate_id, application_id)
        if record is None:
            return _no_application(request, application_id)
        rows = await _answer_rows(uow, candidate_id, record.id)
        await uow.commit()
        return _answers_response(record, rows)


@router.put(
    "/{application_id}/answers",
    response_model=AnswersResponse,
    summary="Set the candidate's own answers",
    responses={status.HTTP_404_NOT_FOUND: {"description": "No such application"}},
)
async def put_answers(
    application_id: str,
    body: PutAnswersRequest,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    ids: IdGenerator = Depends_ids,
    registry: RunRegistry = Depends_run_registry,
) -> AnswersResponse | JSONResponse:
    """Record the answers the candidate typed.

    Each value is stored as the candidate's own - origin
    `MANUAL`, `edited_by_user` - which is the only origin
    the submission checklist accepts for a salary, a
    demographic question or a checkbox.
    """
    candidate_id = _candidate(principal)
    async with uow:
        record = await _record(uow, candidate_id, application_id)
        if record is None:
            return _no_application(request, application_id)
        answers = _repositories(uow).answers
        for field_id, value in body.answers.items():
            await answers.upsert(
                ApplicationAnswerRecord(
                    id=ids.new_id(),
                    candidate_id=str(candidate_id),
                    application_id=str(record.id),
                    field_id=field_id,
                    question_text=field_id,
                    question_type="TEXT",
                    value=value,
                    origin="MANUAL",
                    confidence=None,
                    needs_user_input=False,
                    edited_by_user=True,
                )
            )
        entry = registry.get(record.id)
        if entry is not None:
            entry.answers.update(body.answers)
        rows = await _answer_rows(uow, candidate_id, record.id)
        await uow.commit()
        return _answers_response(record, rows)


@router.patch(
    "/{application_id}/answers/{answer_id}",
    response_model=AnswerPayload,
    summary="Edit one answer",
    responses={status.HTTP_404_NOT_FOUND: {"description": "No such application or answer"}},
)
async def patch_answer(
    application_id: str,
    answer_id: str,
    body: PatchAnswerRequest,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    registry: RunRegistry = Depends_run_registry,
) -> AnswerPayload | JSONResponse:
    """Change one answer's value, as the candidate's own edit.

    The candidate scope is in the repository's `WHERE` clause, so an answer
    that belongs to somebody else is a refusal, never a write.
    """
    candidate_id = _candidate(principal)
    async with uow:
        record = await _record(uow, candidate_id, application_id)
        if record is None:
            return _no_application(request, application_id)
        won = await _repositories(uow).answers.update_value(
            answer_id=answer_id,
            candidate_id=candidate_id,
            value=body.value,
        )
        if not won:
            return _not_found(
                request,
                "answer_not_found",
                f"no answer {answer_id!r} for this candidate",
            )
        entry = registry.get(record.id)
        rows = await _answer_rows(uow, candidate_id, record.id)
        for row in rows:
            if row.id == answer_id:
                if entry is not None:
                    entry.answers[row.field_id] = body.value
                await uow.commit()
                return _answer_payload(row)
        raise PermanentError(
            "the answer disappeared",
            details={"answer_id": answer_id},
        )


@router.post(
    "/{application_id}/approve",
    response_model=ApproveResponse,
    summary="Record the human's submission decision",
    responses={status.HTTP_404_NOT_FOUND: {"description": "No such application"}},
)
async def approve_application(
    application_id: str,
    body: ApproveRequest,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    registry: RunRegistry = Depends_run_registry,
) -> ApproveResponse | JSONResponse:
    """Record the candidate's decision about a reviewed application.

    The decision is held with the run and must be repeated
    on the submit call itself: an approval is an act, not a
    state, and a submit that cannot show its own decision
    is refused.
    """
    candidate_id = _candidate(principal)
    async with uow:
        record = await _record(uow, candidate_id, application_id)
        if record is None:
            return _no_application(request, application_id)
        entry = registry.get(record.id)
        if entry is None:
            raise PermanentError(
                "the application has no open run to approve",
                details={"application_id": application_id},
            )
        decision = ApprovalDecision(
            approved=body.approved,
            eeo_legal=body.eeo_legal,
            notes=body.notes,
        )
        entry.approval = decision
        await uow.commit()
        return ApproveResponse(
            application_id=str(record.id),
            approved=decision.approved,
            eeo_legal=decision.eeo_legal,
        )


# ---------------------------------------------------------------------------
# Skip, fail and retry
# ---------------------------------------------------------------------------
#
# Three status changes the candidate asks for from the review screen, all of them
# through `domain/application/state_machine.py`, which is the only writer of
# `applications.status`. What makes them one implementation is that none of them
# decides anything: `next_status` says whether the move is legal and what it
# becomes, this module reports the answer and writes nothing else.
#
# None of the three can lead to a submission. `skip` and `fail` end the run;
# `retry` returns it to a status the submit endpoint still has to gate on mode,
# on the checklist and on an approval the submit call carries itself. The mode
# ladder is enforced here too (`assert_mode_allows_submission`), so a
# `PREPARE_ONLY` or `FILL_ONLY` application cannot even be failed or retried -
# the same rule the submit gate applies, for the same reason.


def _targets_of(event: ApplicationEvent) -> frozenset[ApplicationStatus]:
    """Every status `event` can produce, read off the transition table.

    Derived rather than written down, so "already there" is answered in the
    table's own vocabulary: if a future event is added with a new target, this
    follows it instead of disagreeing with it.
    """
    return frozenset(
        target for events in TRANSITIONS.values() if (target := events.get(event)) is not None
    )


async def _transition(
    *,
    uow: SqlAlchemyUnitOfWork,
    record: ApplicationRecord,
    candidate_id: CandidateId,
    event: ApplicationEvent,
    reason: str,
    request: Request,
    registry: RunRegistry,
    event_bus: EventBus,
    clock: Clock,
    close_run: bool,
) -> TransitionResponse:
    """Apply one candidate-requested transition, or refuse it.

    The order is the whole design. The idempotent answer comes first, because a
    caller repeating a request whose effect is already in place deserves that
    answer and not a refusal. Then the table decides: `next_status` raises for an
    illegal move, and its message names the status the application is actually
    in - a refusal in the vocabulary the rest of the system speaks, not a second
    one invented here. Only then is the write made, through the same adapter the
    engine uses, and the table's answer is compared with the machine's so a
    machine built on a different table fails loudly.

    Nothing else about the record is touched. The attempt count is carried
    through unchanged (a retry that reset it would erase the history of how many
    tries this application has had) and the persisted answers are never read,
    let alone written.
    """
    previous = record.status
    if previous in _targets_of(event):
        return TransitionResponse(
            application_id=str(record.id),
            status=previous.value,
            previous_status=previous.value,
            event=event.value,
            attempt=record.attempt,
            changed=False,
            reason=reason,
        )

    expected = next_status(previous, event)
    machine = ApplicationStateMachineAdapter(_repositories(uow).applications)
    applied = await machine.transition(record.id, Event(event.value))
    if applied != expected:
        raise PermanentError(
            "the state machine disagrees with the transition table",
            details={
                "application_id": str(record.id),
                "event": event.value,
                "from": previous.value,
                "table_says": expected.value,
                "machine_said": applied.value,
            },
        )
    await event_bus.publish(
        DomainEvent(
            name=APPLICATION_STATUS_CHANGED,
            occurred_at=clock.now(),
            candidate_id=candidate_id,
            payload={
                "event": event.value,
                "previous": previous.value,
                "current": applied.value,
                "mode": record.mode.value,
                "reason": reason,
            },
            trace_id=trace_id_of(request),
            application_id=record.id,
            job_id=record.job_id,
        )
    )
    if close_run:
        # A skipped or failed application is over: the browser it was driving is
        # released here rather than at shutdown, and the run is dropped from the
        # registry so nothing can resume a run whose status says it is finished.
        entry = registry.get(record.id)
        if entry is not None:
            registry.remove(record.id)
            with contextlib.suppress(Exception):
                await entry.run.session.close()
    return TransitionResponse(
        application_id=str(record.id),
        status=applied.value,
        previous_status=previous.value,
        event=event.value,
        attempt=record.attempt,
        changed=True,
        reason=reason,
    )


@router.post(
    "/{application_id}/skip",
    response_model=TransitionResponse,
    summary="Skip an application the candidate does not want",
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "No such application"},
        HTTP_422: {"description": "Skipping is not legal from this status"},
    },
)
async def skip_application(
    application_id: str,
    body: TransitionRequest | None = None,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    registry: RunRegistry = Depends_run_registry,
    event_bus: EventBus = Depends_event_bus,
    clock: Clock = Depends_clock,
) -> TransitionResponse | JSONResponse:
    """Skip: the candidate declines this application and nothing is sent.

    `SKIP` is the table's own verb for it, and it has an edge out of every status
    before the submission starts: `DISCOVERED`, `PLANNING`, `GENERATING_ANSWERS`,
    `GATHERING_CONTEXT`, `VALIDATING`, `PREPARING` and `READY_FOR_REVIEW`. A status
    with no skip edge - `SUBMITTING` and everything after it, `SUBMITTED`,
    `REJECTED`, `DUPLICATE` and `EXPIRED` included - is refused with the status it
    is actually in. Nothing is deleted and nothing is sent; a skipped application
    can be retried, which returns it to `DISCOVERED`.

    `USER_DECLINED` is the table's other "no" and is deliberately not used here:
    it has edges out of `PREPARING` and `READY_FOR_REVIEW` only, so a candidate
    skipping a shortlist they never started planning would be refused. Skip is
    the wider of the two and is the one the button means.
    """
    candidate_id = _candidate(principal)
    reason = _reason_of(body)
    async with uow:
        record = await _record(uow, candidate_id, application_id)
        if record is None:
            return _no_application(request, application_id)
        applied = await _transition(
            uow=uow,
            record=record,
            candidate_id=candidate_id,
            event=ApplicationEvent.SKIP,
            reason=reason,
            request=request,
            registry=registry,
            event_bus=event_bus,
            clock=clock,
            close_run=True,
        )
        await uow.commit()
        return applied


@router.post(
    "/{application_id}/fail",
    response_model=TransitionResponse,
    summary="Record an application the candidate is calling failed",
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "No such application"},
        HTTP_422: {"description": "Failing is not legal from this status or mode"},
    },
)
async def fail_application(
    application_id: str,
    body: TransitionRequest | None = None,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    registry: RunRegistry = Depends_run_registry,
    event_bus: EventBus = Depends_event_bus,
    clock: Clock = Depends_clock,
) -> TransitionResponse | JSONResponse:
    """Record `FAILED` with the candidate's reason.

    The table has an edge into `FAILED` from every status the candidate can watch
    the run from - `GENERATING_ANSWERS` and `READY_FOR_REVIEW` most obviously, and
    `SUBMITTING` for a submission that visibly went wrong - and none from a status
    that has already come to rest (`SUBMITTED`, `REJECTED`, `DUPLICATE`, `EXPIRED`)
    or from one already stopped (`SKIPPED`, `BLOCKED`, `USER_DECLINED`).

    `FAILED` is also the status the dashboard counts as "the agent's to retry", so
    only `REVIEW_AND_SUBMIT` may reach it: a `PREPARE_ONLY` or `FILL_ONLY` run has
    no submission to have failed, and letting it claim one would put a status in
    the funnel that no run could have produced.

    The reason travels on the `application.status_changed` event. It is the
    candidate's own words, so it is bounded, it is never logged as a log line and
    it is never stored in `blocked_reason` - that column describes a *blocked*
    application, and a failure reason filed there would be read back as a policy
    block.

    Failing an application that is already `FAILED` is answered, not refused:
    `changed: false`, same status, same attempt count. A double-clicked button is
    a client asking the same question twice.
    """
    candidate_id = _candidate(principal)
    reason = _reason_of(body)
    async with uow:
        record = await _record(uow, candidate_id, application_id)
        if record is None:
            return _no_application(request, application_id)
        assert_mode_allows_submission(record.mode)
        applied = await _transition(
            uow=uow,
            record=record,
            candidate_id=candidate_id,
            event=ApplicationEvent.FAIL,
            reason=reason,
            request=request,
            registry=registry,
            event_bus=event_bus,
            clock=clock,
            close_run=True,
        )
        await uow.commit()
        return applied


@router.post(
    "/{application_id}/retry",
    response_model=TransitionResponse,
    summary="Put a failed or blocked application back in the queue",
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "No such application"},
        HTTP_422: {"description": "Retrying is not legal from this status or mode"},
    },
)
async def retry_application(
    application_id: str,
    body: TransitionRequest | None = None,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    registry: RunRegistry = Depends_run_registry,
    event_bus: EventBus = Depends_event_bus,
    clock: Clock = Depends_clock,
) -> TransitionResponse | JSONResponse:
    """Return the application to a status a run can continue from.

    The table's `RETRY` edges decide where: `FAILED`, `BLOCKED`, `SKIPPED` and
    `USER_DECLINED` go back to `DISCOVERED`, and a `SUBMITTING` application whose
    submit crashed goes back to `READY_FOR_REVIEW` - never straight to
    `SUBMITTING`, because a retry must not be able to re-enter the one status
    that leads to submission without passing review again. Every other status,
    `SUBMITTED` and `EXPIRED` included, is refused with the status it is in.

    **A retry preserves everything that is already known.** The attempt count
    travels through the transition untouched, and the persisted answers are never
    read or written: a candidate who typed their phone number does not type it
    again because a run failed. `retry` moves a status and nothing else.

    Only `REVIEW_AND_SUBMIT` may retry, for the same reason only it may fail: the
    retry's destination is a status the submit gate applies to, and a mode that
    can never submit must not be able to enter its queue.

    The run is *not* closed on a retry. A `SUBMITTING` application being retried
    may still hold the browser it crashed in, and closing it would turn a retry
    into a restart.
    """
    candidate_id = _candidate(principal)
    reason = _reason_of(body)
    async with uow:
        record = await _record(uow, candidate_id, application_id)
        if record is None:
            return _no_application(request, application_id)
        assert_mode_allows_submission(record.mode)
        applied = await _transition(
            uow=uow,
            record=record,
            candidate_id=candidate_id,
            event=ApplicationEvent.RETRY,
            reason=reason,
            request=request,
            registry=registry,
            event_bus=event_bus,
            clock=clock,
            close_run=False,
        )
        await uow.commit()
        return applied


def _reason_of(body: TransitionRequest | None) -> str:
    """The reason a transition carries, trimmed, or an empty one.

    A `None` body is a legal call: all three transitions are one click, and
    making a body mandatory would make the button in the review screen carry a
    field it has no reason to ask for.
    """
    if body is None:
        return ""
    return body.reason.strip()


@router.post(
    "/{application_id}/submit",
    response_model=SubmitResponse,
    summary="Submit after review, once, with proof",
    responses={status.HTTP_404_NOT_FOUND: {"description": "No such application"}},
)
async def submit_application(
    application_id: str,
    body: SubmitRequest,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    registry: RunRegistry = Depends_run_registry,
    event_bus: EventBus = Depends_event_bus,
    clock: Clock = Depends_clock,
) -> SubmitResponse | JSONResponse:
    """Submit the reviewed application (spec §53, §54).

    The mode gate, the checklist and the explicit approval
    all refuse before the browser is touched, and the
    status change itself is a compare-and-set on the
    submission token: a second submit - concurrent or
    replayed - updates zero rows and is reported as a
    duplicate, never as a second submission.
    """
    candidate_id = _candidate(principal)
    async with uow:
        record = await _record(uow, candidate_id, application_id)
        if record is None:
            return _no_application(request, application_id)
        # The mode ladder first, so a prepare-only or fill-only run is told
        # exactly what it may not do rather than that it has nothing to submit.
        assert_mode_allows_submission(record.mode)
        entry = registry.get(record.id)
        if entry is None or entry.outcome is None:
            raise PermanentError(
                "the application has no filled form to submit",
                details={"application_id": application_id},
            )
        job = await _job(uow, candidate_id, str(record.job_id))
        approval = _approval_of(body)
        applications = _repositories(uow).applications
        use_case = SubmitApplicationUseCase(
            repository=applications,
            state_machine=ApplicationStateMachineAdapter(applications),
            events=event_bus,
            clock=clock,
        )
        outcome = await use_case.execute(
            SubmissionRequest(
                application_id=record.id,
                candidate_id=candidate_id,
                job_id=record.job_id,
                mode=record.mode,
                job=job,
                outcome=entry.outcome,
                run=entry.run,
                approval=approval,
                resume_id=(ResumeId(body.resume_id) if body.resume_id is not None else None),
                trace_id=trace_id_of(request),
            )
        )
        if outcome.submitted:
            registry.remove(record.id)
            await entry.run.session.close()
        await uow.commit()
        return SubmitResponse(
            application_id=str(record.id),
            status=outcome.status.value,
            submitted=outcome.submitted,
            duplicate=outcome.duplicate,
            confirmation=(
                _confirmation_payload(outcome.confirmation)
                if outcome.confirmation is not None
                else None
            ),
        )


@router.get(
    "/{application_id}/screenshot",
    response_model=ScreenshotResponse,
    summary="Mint a time-limited link to the run's latest screenshot",
    responses={status.HTTP_404_NOT_FOUND: {"description": "No such application"}},
)
async def get_screenshot(
    application_id: str,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    signer: TokenSigner = Depends_signer,
    clock: Clock = Depends_clock,
    registry: RunRegistry = Depends_run_registry,
) -> ScreenshotResponse | JSONResponse:
    """The run's latest screenshot, as a link that stops working.

    What this returns is not a storage object id. A screenshot of a
    candidate's own filled form is their data, and an id that outlives the
    request is a permanent handle to it that nobody ever chose to keep -
    which is why the old `expires_at` was decoration: nothing expired.

    So the reference is a capability instead: HMAC over the application, the
    candidate, the stored object and an expiry, carried in a URL that is
    refused once it expires, once it is edited, and to any other candidate.
    `SCREENSHOT_TTL` is how long it is good for.
    """
    candidate_id = _candidate(principal)
    async with uow:
        record = await _record(uow, candidate_id, application_id)
        if record is None:
            return _no_application(request, application_id)
        entry = registry.get(record.id)
        await uow.commit()
    screenshots = (
        entry.outcome.screenshots if entry is not None and entry.outcome is not None else ()
    )
    latest = screenshots[-1] if screenshots else None
    if latest is None:
        return ScreenshotResponse(application_id=str(record.id))
    expires_at = clock.now() + SCREENSHOT_TTL
    token = _screenshot_token(
        application_id=record.id,
        candidate_id=candidate_id,
        object_id=latest,
        expires_at=expires_at,
        signer=signer,
    )
    return ScreenshotResponse(
        application_id=str(record.id),
        screenshot=str(request.url_for("download_screenshot", token=token)),
        expires_at=expires_at,
    )


@router.get(
    "/screenshots/{token}",
    response_class=Response,
    summary="Stream the screenshot a signed link names",
)
async def download_screenshot(
    token: str,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    signer: TokenSigner = Depends_signer,
    clock: Clock = Depends_clock,
    storage: Storage = Depends_storage,
) -> Response:
    """Serve the bytes behind a screenshot link, once the link is proven.

    Four things have to hold, and they are checked in that order because
    each is cheaper than the next and none of them may be skipped: the
    signature verifies in constant time, the token's candidate is the
    authenticated one, the expiry has not passed, and the application still
    resolves for this candidate. The last check is not redundant with the
    second - it is the one that stops a link minted before the application
    was deleted or reassigned from still resolving.

    The raw object id never leaves through a response body: it travels only
    inside the signed payload, which is what makes the link verifiable and
    what makes it useless once altered or expired.
    """
    candidate_id = _candidate(principal)
    grant = _read_screenshot_grant(token, signer=signer)
    if str(grant.candidate_id) != str(candidate_id):
        raise _refuse_link("issued to another candidate")
    if clock.now() >= grant.expires_at:
        raise _refuse_link("expired")
    async with uow:
        record = await _record(uow, candidate_id, str(grant.application_id))
        await uow.commit()
    if record is None:
        return _no_application(request, str(grant.application_id))
    data = await storage.get(grant.object_id, owner=candidate_id)
    return Response(
        content=data,
        media_type=_content_type_of(data),
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


def _plan_from_rows(
    record: ApplicationRecord, rows: tuple[ApplicationAnswerRecord, ...]
) -> PlanPayload:
    """The plan the persisted answer rows describe.

    A plan the process no longer holds is reconstructed
    from its persisted fields: the review screen shows
    what was planned, and the origins say where every
    value came from. What the rows cannot carry - which
    fields were required, how complex the flow was - is
    left empty rather than guessed.
    """
    return PlanPayload(
        job_id=str(record.job_id),
        application_id=str(record.id),
        mode=record.mode.value,
        complexity=None,
        warnings=[],
        fields=[
            FieldPayload(
                field_id=row.field_id,
                label=row.question_text,
                kind=row.question_type,
                required=False,
                category="unknown",
                answer=row.value or "",
                origin=row.origin,
                confidence=0.0,
                evidence_ids=[],
                resume_id=None,
                options=[],
                step_index=0,
                section=None,
                note=None,
            )
            for row in rows
        ],
    )


__all__ = ["router"]
