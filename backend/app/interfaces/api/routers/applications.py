"""Application endpoints (spec §30, §31, §44, §45, §53, §54).

The lifecycle these endpoints expose is the one the engine
owns: prepare plans and holds the run it opened, start
continues that run to the review page, pause and resume
carry it through an interrupt, approve records the candidate's
authorization, and submit is the one irreversible act - gated by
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
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Any, Literal, cast
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, StringConstraints

from app.agents.reviewer import ReviewerAgent
from app.application.answers.review import ReviewLoop, ReviewOutcome
from app.application.answers.validate import TruthfulnessValidator
from app.application.application.execute import (
    APPLICATION_STATUS_CHANGED,
    BROWSER_MODES,
    ATSResolver,
    BrowserSessionFactory,
    FillApplicationUseCase,
    FillOutcome,
    StartApplicationUseCase,
    StartedRun,
    build_execution_engine,
)
from app.application.application.interrupts import (
    HmacTokenSigner,
    Pause,
    ResumeInput,
    SpentResumeTokens,
    TokenSigner,
)
from app.application.application.managed_helpers import execution_request as _execution_request
from app.application.application.managed_helpers import manual_pause as _manual_pause
from app.application.application.managed_helpers import pause_of as _pause_of
from app.application.application.owned_planner import build_owned_planner
from app.application.application.planner import (
    ApplicationPlan,
    ApplicationPlanner,
    PlannedField,
)
from app.application.application.plans import persist_application_plan
from app.application.application.prepare_owned import prepare_owned_application
from app.application.application.read import get_owned_application, read_owned_applications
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
from app.application.system.stop_policy import StopPolicy
from app.config.settings import get_settings
from app.domain.application.listing import display_stage, next_action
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
from app.domain.common.errors import NeedsUserActionError, PermanentError
from app.domain.common.ids import (
    ApplicationId,
    CandidateId,
    JobId,
    ResumeId,
    SessionId,
)
from app.domain.common.pagination import DEFAULT_PAGE_SIZE
from app.domain.job.job import Job
from app.domain.ports import (
    ApplicationRecord,
    ApplicationStatus,
    BrowserSession,
    DomainEvent,
    Event,
    EventBus,
    OperationMode,
    Storage,
    UnitOfWork,
)
from app.domain.resume import to_selection_resume
from app.domain.resume.resume import Resume
from app.domain.workflow.tools import (
    ToolCapability,
    WorkflowContext,
    capabilities,
    choose_next_tool,
)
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
    restored_review_origin,
)
from app.infrastructure.db.mappers.job import record_to_job
from app.infrastructure.db.repositories.sql.unmatched import (
    SqlUnmatchedQuestionRepository,
)
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.observability import metrics
from app.infrastructure.storage.local import LocalStorage
from app.interfaces.api.middleware.errors import (
    HTTP_422,
    PROBLEM_TYPE,
    problem,
    trace_id_of,
)
from app.interfaces.api.routers.deps import Depends_principal

if TYPE_CHECKING:
    from app.config.settings import Settings

    # The repository bag is private to the UoW module, but it is exactly what
    # `Depends(get_uow)` produces, and naming it here is what lets this router
    # be checked against the repositories it calls rather than against `Any`.
    from app.infrastructure.db.uow import _RepositoryBag
    from app.infrastructure.email.gmail_reader import GmailVerificationReader

router = APIRouter(prefix="/applications", tags=["applications"])

logger = logging.getLogger(__name__)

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


def get_spent_tokens(request: Request) -> SpentResumeTokens:
    """FastAPI dependency: this process's already-honoured resume tokens.

    Made on first use and held on `app.state`, which is where the run
    registry these tokens guard also lives. It is deliberately not a table:
    a resume token belongs to a run this process is holding, and a restart
    that loses the set costs a re-pause rather than a replay, because the
    pause a pre-restart token names no longer exists here either.
    """
    spent = getattr(request.app.state, "spent_resume_tokens", None)
    if spent is None:
        spent = SpentResumeTokens()
        request.app.state.spent_resume_tokens = spent
    return spent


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

Depends_spent_tokens = Depends(get_spent_tokens)
Depends_storage = Depends(get_storage)


# ---------------------------------------------------------------------------
# Request and response models
# ---------------------------------------------------------------------------


class PrepareRequest(BaseModel):
    """Create an application and its plan."""

    job_id: str
    resume_id: str | None = None
    url: str = ""
    mode: OperationMode = OperationMode.PREPARE_ONLY
    #: Bounded like the `Idempotency-Key` header the other two guarded
    #: operations carry: this key is stored in a column, so a key of
    #: unbounded length would be a row of unbounded width.
    idempotency_key: str = Field(min_length=1, max_length=255)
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
    #: The agent's text for a question the documents could not answer.
    #: Separate from `answer` on purpose: a draft is a proposal the
    #: candidate confirms, and every gate that decides what may be sent
    #: must keep treating this field as unanswered (`PlannedField.draft`).
    draft: str = ""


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


class StartRequest(BaseModel):
    """What one start of a run is being asked to do.

    `dry_run` is the candidate's own switch for this run, not a setting: it
    asks the engine to fill the form, screenshot the review page and stop
    there, ending the run in a status nothing may submit from. The default
    is the ordinary run, so a caller that says nothing gets exactly the
    behaviour it always got.
    """

    dry_run: bool = False


class StartResponse(BaseModel):
    """The run's state after a start or a resume."""

    application_id: str
    status: str
    mode: str
    dry_run: bool = False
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
    """The candidate's explicit authorization to submit an application."""

    approved: bool
    eeo_legal: str = "skipped"
    notes: str = ""
    source: Literal["review"] = "review"
    preview_token: str | None = None
    resume_id: str | None = None


class ApproveResponse(BaseModel):
    """The recorded decision."""

    application_id: str
    approved: bool
    eeo_legal: str
    authorization_id: str | None = None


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
    authorization_id: str | None = None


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


class ConfirmSubmissionRequest(BaseModel):
    """The candidate's own confirmation that the application went out.

    The artefact is the candidate's words about what the vendor told them -
    the text the confirmation carried, the URL it landed on, and when it
    says it arrived. It is written here rather than read from the page
    because that is the whole difference between this endpoint and the
    one that refused to guess: the browser already said it could not
    confirm, which is why the application is `SUBMISSION_UNCERTAIN`. A
    confirmation inferred from the page would be the guess the status
    declined to make.
    """

    artefact: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=4000),
    ]
    url: str | None = Field(default=None, max_length=2000)
    confirmed_at: datetime | None = None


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
    job_title: str | None = None
    company: str | None = None
    canonical_posting_id: str | None = None
    stage: str
    submitted_at: datetime | None = None
    last_activity_at: datetime
    last_activity_kind: str
    next_action: str
    confirmation_ref: str | None = None


class ApplicationListResponse(BaseModel):
    """One page of the candidate's applications, newest first."""

    count_available: bool = False
    total_matching: int | None = None
    items: list[ApplicationSummary] = Field(default_factory=list)
    next_cursor: str | None = None
    has_more: bool = False


class ToolCapabilityPayload(BaseModel):
    """A tool the orchestration layer may expose to a model."""

    name: str
    description: str
    requires_browser: bool
    requires_user_confirmation: bool


class NextToolResponse(BaseModel):
    """The server-authorized next action for one application."""

    application_id: str
    status: str
    mode: str
    next_tool: ToolCapabilityPayload
    reason: str
    available_tools: list[ToolCapabilityPayload] = Field(default_factory=list)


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
    return await get_owned_application(
        repository=_repositories(uow).applications,
        candidate_id=candidate_id,
        application_id=ApplicationId(application_id),
    )


class _AnswerRevisions:
    """`jobagent_answer_revisions_total`, as the review loop's emitter.

    The counter is declared in the observability module and owned there. This
    adapter lives in the interfaces layer because the application layer may not
    import infrastructure, and a loop that cannot report its outcome is a loop
    nobody can watch failing.
    """

    def emit(self, outcome: ReviewOutcome) -> None:
        metrics.ANSWER_REVISIONS.labels(outcome=str(outcome)).inc()


def _review_loop(llm: Any, *, knowledge: CareerKnowledgeBase) -> ReviewLoop | None:
    """The optional judge of an open-ended answer, or `None`.

    Built here rather than in the application layer because the application
    layer may not read settings: the flag, the counter and the loop are all
    wired at this composition root, and the route between them is one call.

    With the flag off nothing is constructed, so the default path makes the
    same LLM calls it made before this existed - the reviewer is cost and
    latency an operator opts into, not a step an answer silently depends on.
    """
    settings = get_settings()
    if not settings.answers.reviewer_enabled:
        return None
    return ReviewLoop(
        reviewer=ReviewerAgent(llm),
        truthfulness=TruthfulnessValidator(llm, knowledge),
        enabled=True,
        max_revisions=settings.answers.reviewer_max_revisions,
        score_threshold=settings.answers.reviewer_score_threshold,
        emitter=_AnswerRevisions(),
    )


async def _planner(
    *,
    uow: SqlAlchemyUnitOfWork,
    request: Request,
    job: Job,
    candidate_id: CandidateId,
    llm_override: Any = None,
) -> ApplicationPlanner:
    """The planner for one job, from the candidate's own data.

    The knowledge base is assembled from the candidate's
    profile and career facts - never the whole CV - and
    the resume selection is the deterministic strategy,
    so a plan does not depend on an embedding model
    being configured.
    """
    llm = llm_override if llm_override is not None else request.app.state.llm
    return await build_owned_planner(
        uow=uow,
        job=job,
        candidate_id=candidate_id,
        llm=llm,
        review_loop=lambda knowledge: _review_loop(llm, knowledge=knowledge),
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


def _verification_mailbox(settings: Settings) -> GmailVerificationReader | None:
    """The candidate's own mailbox, wired only when every part is configured.

    The reader is opt-in twice over: the autopilot master switch, and the
    Gmail verification feature with its own OAuth credential. Any missing
    piece is no mailbox, which the engine reads as "verification walls
    pause for a human" - the default the mode ships with.
    """
    autopilot = settings.autopilot
    if not (autopilot.enabled and autopilot.gmail_verification_enabled):
        return None
    if not (
        autopilot.gmail_client_id
        and autopilot.gmail_client_secret
        and autopilot.gmail_refresh_token
    ):
        return None
    from app.infrastructure.email.gmail_reader import (
        GmailVerificationReader,
        GoogleOAuthTokenProvider,
    )

    return GmailVerificationReader(
        token_provider=GoogleOAuthTokenProvider(
            client_id=autopilot.gmail_client_id,
            client_secret=autopilot.gmail_client_secret,
            refresh_token=autopilot.gmail_refresh_token,
        )
    )


async def _engine(
    *,
    uow: SqlAlchemyUnitOfWork,
    request: Request,
    job: Job,
    candidate_id: CandidateId,
    target_host: str,
    additional_authorize: Callable[[], Awaitable[None]] | None = None,
    llm_override: Any = None,
) -> Any:
    """The execution engine, wired to this request's transaction.

    Typed as `Any` for one reason: the engine's class is private to
    `execute.py`, and naming it here would make this module part of a
    refactor of that one. Both use cases it is handed to are typed, so
    nothing untyped is reachable from here.
    """
    # The triage queue is the only store the engine needs that is not in the
    # repository bag: it holds candidate data, so it is built from the
    # request's transaction and the installation cipher exactly as the
    # answer-bank router builds its own. Both production paths come through
    # here - the API route and the worker's workspace - so one wiring is the
    # whole feature. The cipher comes off `app.state`, which is the settings
    # the app was actually built with: reading the process-wide settings here
    # would sign with a key the deployment never configured.
    settings = request.app.state.settings
    cipher = AesGcmCipher(EnvMasterKeyProvider(settings.security.master_key))
    repositories = _repositories(uow)
    from app.domain.connections.capability import ServiceType
    from app.interfaces.api.capabilities import connection_authorizer

    connection_check = connection_authorizer(request, candidate_id, ServiceType.BROWSER, get_uow)

    async def authorize() -> None:
        if additional_authorize is not None:
            await additional_authorize()
        await connection_check()

    mailbox = _verification_mailbox(settings)
    autopilot_log = None
    if mailbox is not None:
        from app.infrastructure.application.autopilot_log import SqlAutopilotEventLog
        from app.infrastructure.db.engine import build_engine

        autopilot_log = SqlAutopilotEventLog(build_engine(settings))

    return build_execution_engine(
        planner=await _planner(
            uow=uow,
            request=request,
            job=job,
            candidate_id=candidate_id,
            llm_override=llm_override,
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
        unmatched=SqlUnmatchedQuestionRepository(uow.session, cipher=cipher),
        authorize_browser=authorize,
        mailbox=mailbox,
        autopilot_log=autopilot_log if mailbox is not None else None,
    )


async def _resumes(
    uow: SqlAlchemyUnitOfWork, candidate_id: CandidateId, resume_id: str | None = None
) -> tuple[Resume, ...]:
    """The candidate's selectable resumes."""
    documents = await _repositories(uow).resumes.list_for_candidate(candidate_id=candidate_id)
    if resume_id is not None:
        documents = tuple(document for document in documents if str(document.id) == resume_id)
        if not documents:
            raise HTTPException(status_code=404, detail="The selected owned resume was not found.")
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
    await persist_application_plan(uow, record=record, plan=plan, ids=ids)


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
        draft=field.draft,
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


def _utc(moment: datetime) -> datetime:
    """The instant as UTC, so a timestamp without a zone is still one.

    A naive `confirmed_at` would be dropped by the evidence reader - it
    refuses a timestamp it cannot place - and an honest gap is worse here
    than a placement the candidate's own submission implied.
    """
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _dry_run_of(record: ApplicationRecord, outcome: FillOutcome | None) -> bool:
    """Whether this application stands where a dry run leaves it.

    The held run's own answer is preferred - it is what the engine was asked
    to do - and the row is the fallback for a read with no run held, because
    `DRY_RUN_COMPLETED` is a status only a dry run reaches. Both sources say
    the same thing, and neither is allowed to say it alone: a field that
    disagreed with the status would be a comfortable lie about whether
    anything could still be sent.
    """
    if outcome is not None:
        return outcome.dry_run
    return record.status is ApplicationStatus.DRY_RUN_COMPLETED


def _start_response(record: ApplicationRecord, entry: RunEntry | None) -> StartResponse:
    """The run's state, as the start endpoint returns it."""
    outcome = entry.outcome if entry is not None else None
    plan = outcome.plan if outcome is not None else None
    pause = _pause_of(entry) if entry is not None else None
    return StartResponse(
        application_id=str(record.id),
        status=(outcome.status if outcome is not None else record.status).value,
        mode=record.mode.value,
        dry_run=_dry_run_of(record, outcome),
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


def _approval_of(body: SubmitRequest) -> ApprovalDecision:
    """The approval the submit call carries itself, or a refusal.

    Only the body counts. A decision recorded earlier by `/approve` does
    not authorize this submit: approval is an act, not a reusable state.
    A body with no decision becomes an explicit refusal, which the
    submission controller raises as a question for the candidate rather than
    treating as consent.
    """
    if body.approval is None:
        return ApprovalDecision(approved=False)
    return ApprovalDecision(
        approved=body.approval.approved,
        eeo_legal=body.approval.eeo_legal,
        notes=body.approval.notes,
        source=body.approval.source,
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
    """Close a browser this request is finished with, and say so if it fights.

    The shutdown sweep only runs when the process exits, and a session the
    engine opened *during* a request is not in the registry until the
    request has answered - so a request that fails after that point, or
    a submit whose browser is no longer needed, must close it here or
    the Chromium outlives the call that leaked it.

    `BrowserManager.close()` raises rather than swallowing when it
    cannot shut a browser down cleanly, and that signal is deliberately
    left alone at its source. It is suppressed *here*, at the call site,
    where the answer this request owes its caller is the submission's
    own and not the shutdown's - and logged, because a browser nothing
    could close is a Chromium nothing else will ever close.
    """
    if run is None:
        return
    try:
        await run.session.close()
    except Exception:
        logger.warning(
            "a browser session could not be closed and was abandoned",
            exc_info=True,
        )


async def _release_the_run(
    registry: RunRegistry, application_id: ApplicationId, entry: RunEntry
) -> None:
    """End this application's hold on its browser.

    Called after the commit has decided, never before: a failure raised
    between here and the commit would roll back a row the row's status
    already contradicts. An entry that is not in the registry any more -
    another request took this one's submit and released it - is closed
    again, which is a no-op rather than a leak.
    """
    registry.remove(application_id)
    await _close_quietly(entry.run)


def _holds_a_dry_run(entry: RunEntry | None) -> bool:
    """Whether the held run is the artifact of a finished dry run.

    A dry run leaves its outcome on the registry on purpose: the review
    screen reads the screenshots and the status from that entry. Leaving it
    there also means a start that arrives next would be answered with that
    artifact instead of walking the form again, which is the difference
    between a candidate reviewing a dry run and the same candidate asking
    for the real one.
    """
    return entry is not None and entry.outcome is not None and entry.outcome.dry_run


async def _release_the_dry_run(
    registry: RunRegistry, application_id: ApplicationId, entry: RunEntry
) -> None:
    """Let go of a dry run's evidence, so a start can open a new run.

    The release is the same one a skip performs - drop the entry, close the
    session - because the browser a dry run drove has nothing left to do:
    the screenshots it captured are stored objects the review screen can
    still open, and the answers and the plan it filled are persisted rows.
    Nothing else about the application is touched: a dry run that turns into
    a real one costs one more browser, not one more form.
    """
    await _release_the_run(registry, application_id, entry)


def _refuse_unless_the_run_may_submit(entry: RunEntry) -> None:
    """The live run is at review, unpaused, and in a mode that may submit.

    A held run is the only thing that can click, so the run's own state
    is asked here rather than inferred from the row: `FillOutcome.can_submit`
    is the outcome's verdict on itself - not paused, at the review page,
    mode permits submitting - and the API's own pause is checked beside
    it, because `/pause` mints a pause the engine's outcome has not read.

    Anything else is a question for the candidate rather than a refusal.
    The browser is waiting on them, and "answer what it is asking and
    resume" is both truer and more useful than a 422 for a form that has
    simply not been filled in yet - and it is what keeps the browser open,
    because the form they have to answer is in it.
    """
    outcome = entry.outcome
    assert outcome is not None  # every caller checks before it calls this
    if entry.pause is not None or not outcome.can_submit:
        raise NeedsUserActionError(
            "this run is not at a review page ready to submit",
            prompt=(
                "The browser is waiting on you: answer what it is asking, "
                "resume the run, and submit again."
            ),
            details={
                "status": outcome.status.value,
                "paused": entry.pause is not None,
            },
        )


def _duplicate_submission(record: ApplicationRecord) -> SubmitResponse:
    """The answer for an application the employer already has.

    A submit that arrives after the row says `SUBMITTED` is a replay of
    something that already happened - the middleware answers the ones it
    recognises, and this covers the rest, so the response carries the same
    `duplicate` the use case reports rather than a complaint about a form
    that is no longer there.
    """
    return SubmitResponse(
        application_id=str(record.id),
        status=ApplicationStatus.SUBMITTED.value,
        submitted=True,
        duplicate=True,
        confirmation=None,
    )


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
    if body.mode is OperationMode.PREPARE_ONLY:

        async def engine_factory(work: UnitOfWork, owned_job: Job, owner: CandidateId) -> Any:
            return await _engine(
                uow=cast(SqlAlchemyUnitOfWork, work),
                request=request,
                job=owned_job,
                candidate_id=owner,
                target_host=_host_of(body.url or owned_job.apply_url or ""),
            )

        async def refresh(stored: Any, work: UnitOfWork) -> Any:
            from app.interfaces.api.listing_evidence import refresh_owned_listing

            country = (
                stored.raw_source_data.get("agent_listing_evidence", {})
                .get("geographic_eligibility", {})
                .get("country")
            )
            return await refresh_owned_listing(
                stored, request=request, uow=cast(SqlAlchemyUnitOfWork, work), country=country
            )

        prepared = await prepare_owned_application(
            uow=uow,
            candidate_id=candidate_id,
            job_id=JobId(body.job_id),
            application_id=ApplicationId(ids.new_id()),
            idempotency_key=body.idempotency_key,
            ids=ids,
            clock=clock,
            engine_factory=engine_factory,
            user_answers=body.user_answers,
            resume_id=ResumeId(body.resume_id) if body.resume_id else None,
            refresh=refresh if getattr(request.app.state, "sources", None) is not None else None,
        )
        outcome = prepared.outcome
        if outcome is None:
            async with uow:
                return await _replayed(
                    uow,
                    prepared.record,
                    candidate_id,
                    await _job(uow, candidate_id, body.job_id),
                    registry,
                )
        return PrepareResponse(
            application_id=str(prepared.record.id),
            status=outcome.status.value,
            mode=outcome.mode.value,
            opened_browser=False,
            plan=_plan_payload(outcome.plan),
        )
    async with uow:
        # A provider the candidate disabled is a refusal, not a retry, so it is
        # answered before anything that depends on the listing: the browser
        # gate used to run only when the engine was built, which is after the
        # listing check, so a disabled browser could be reported as a listing
        # problem the candidate cannot act on.
        from app.domain.connections.capability import ServiceType
        from app.interfaces.api.capabilities import connection_authorizer

        await connection_authorizer(request, candidate_id, ServiceType.BROWSER, get_uow)()
        job = await _job(uow, candidate_id, body.job_id)
        from app.application.application.policy import enforce_listing_availability
        from app.interfaces.api.submission_policy import enforce_saved_exclusions

        await enforce_saved_exclusions(job, candidate_id=candidate_id, uow=uow)
        # Refresh through the configured source, after the exclusion check and
        # before planning. Imported/manual jobs can remain explicitly unverified.
        if getattr(request.app.state, "sources", None) is not None:
            from app.interfaces.api.listing_evidence import refresh_owned_listing

            stored_job = await _repositories(uow).jobs.get(job.id, candidate_id=candidate_id)
            assert stored_job is not None
            country = (
                stored_job.raw_source_data.get("agent_listing_evidence", {})
                .get("geographic_eligibility", {})
                .get("country")
            )
            stored_job = await refresh_owned_listing(
                stored_job, request=request, uow=uow, country=country
            )
            job = record_to_job(stored_job)
            await enforce_saved_exclusions(job, candidate_id=candidate_id, uow=uow)
        try:
            enforce_listing_availability(job)
        except NeedsUserActionError:
            await uow.commit()
            raise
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
                resumes=await _resumes(uow, candidate_id, body.resume_id),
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
    sort: Literal["attention", "activity", "submitted"] = "attention",
    status: ApplicationStatus | None = None,
    job_id: uuid.UUID | None = None,
    company: str | None = None,
) -> ApplicationListResponse:
    """One page of the candidate's applications, newest first.

    Scoped to the principal: there is no id to guess and no parameter that
    could widen it. The cursor is the repository's, so an application created
    between two pages cannot shift the window the second page reads.
    """
    candidate_id = _candidate(principal)
    page = await read_owned_applications(
        uow=uow,
        candidate_id=candidate_id,
        cursor=cursor,
        limit=limit,
        sort=sort,
        status=status,
        job_id=JobId(str(job_id)) if job_id else None,
        company=company,
    )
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
        job_title=record.job_title,
        company=record.company,
        canonical_posting_id=str(record.job_id) if record.job_title else None,
        stage=display_stage(record.status.value, record.submitted_at),
        submitted_at=record.submitted_at,
        last_activity_at=max(
            record.updated_at,
            record.status_changed_at or record.updated_at,
            record.submitted_at or record.updated_at,
        ),
        last_activity_kind="Status changed" if record.status_changed_at else "Application updated",
        next_action=next_action(
            display_stage(record.status.value, record.submitted_at), record.mode.value
        ),
        confirmation_ref=record.confirmation_ref if record.submitted_at else None,
    )


def _tool_payload(capability: ToolCapability) -> ToolCapabilityPayload:
    """Serialize a domain capability without exposing implementation objects."""
    return ToolCapabilityPayload(
        name=capability.name.value,
        description=capability.description,
        requires_browser=capability.requires_browser,
        requires_user_confirmation=capability.requires_user_confirmation,
    )


@router.get(
    "/{application_id}/next-tool",
    response_model=NextToolResponse,
    summary="Get the server-authorized next orchestration tool",
    responses={status.HTTP_404_NOT_FOUND: {"description": "No such application"}},
)
async def next_application_tool(
    application_id: str,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    registry: RunRegistry = Depends_run_registry,
) -> NextToolResponse | JSONResponse:
    """Return bounded tool guidance for an LLM or worker.

    Approval is read from the process-owned run, never from a model request.
    The route is advisory; every mutating endpoint repeats its own state,
    mode, checklist, and approval checks.
    """
    candidate_id = _candidate(principal)
    async with uow:
        record = await _record(uow, candidate_id, application_id)
        if record is None:
            return _no_application(request, application_id)
        entry = registry.get(record.id)
        approved = bool(
            entry is not None and entry.approval is not None and entry.approval.approved
        )
        needs_user_input = bool(entry is not None and entry.pause is not None)
        decision = choose_next_tool(
            WorkflowContext(
                mode=record.mode,
                status=record.status,
                needs_user_input=needs_user_input,
                approved=approved,
            )
        )
        await uow.commit()
    return NextToolResponse(
        application_id=str(record.id),
        status=record.status.value,
        mode=record.mode.value,
        next_tool=_tool_payload(decision.capability),
        reason=decision.reason,
        available_tools=[_tool_payload(capability) for capability in capabilities()],
    )


@router.get("/{application_id}/confirmation", response_model=ConfirmationPayload)
async def get_confirmation(
    application_id: str,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> ConfirmationPayload | JSONResponse:
    async with uow:
        record = await _record(uow, _candidate(principal), application_id)
        if record is None:
            return _no_application(request, application_id)
        if record.submitted_at is None or record.confirmation_evidence is None:
            raise NeedsUserActionError("No verified submission confirmation is stored.")
        evidence = record.confirmation_evidence
        return ConfirmationPayload(
            url=str(evidence["url"]),
            text=str(evidence["text"]),
            captured_at=record.submitted_at,
            screenshot=str(evidence.get("screenshot") or ""),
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
        persisted_ids: list[str] = []
        persisted_checkpoint = None
        if entry is None:
            from sqlalchemy.ext.asyncio import AsyncSession

            if isinstance(uow.session, AsyncSession):
                from sqlalchemy import select

                from app.infrastructure.db.models import (
                    ATSStepJournalRow,
                )
                from app.infrastructure.db.models import (
                    BrowserSession as BrowserSessionRow,
                )

                journals = (
                    await uow.session.scalars(
                        select(ATSStepJournalRow).where(
                            ATSStepJournalRow.candidate_id == str(candidate_id),
                            ATSStepJournalRow.application_id == uuid.UUID(application_id),
                        )
                    )
                ).all()
                persisted_ids = list(
                    dict.fromkeys(
                        item["field_id"]
                        for journal in journals
                        for item in journal.payload.get("field_journal", [])
                        if item.get("filled")
                    )
                )
                browser_row = await uow.session.scalar(
                    select(BrowserSessionRow).where(
                        BrowserSessionRow.candidate_id == str(candidate_id),
                        BrowserSessionRow.application_id == uuid.UUID(application_id),
                    )
                )
                persisted_checkpoint = browser_row.checkpoint if browser_row else None
        await uow.commit()
    outcome = entry.outcome if entry is not None else None
    pause = _pause_of(entry) if entry is not None else None
    return StartResponse(
        application_id=str(record.id),
        status=record.status.value,
        mode=record.mode.value,
        dry_run=_dry_run_of(record, outcome),
        plan=(
            _plan_payload(outcome.plan) if outcome is not None else _plan_from_rows(record, rows)
        ),
        checkpoint=(
            outcome.checkpoint.to_payload()
            if outcome is not None
            else (entry.run.checkpoint.to_payload() if entry is not None else persisted_checkpoint)
        ),
        pause=_pause_payload(pause) if pause is not None else None,
        steps_filled=list(outcome.steps_filled) if outcome is not None else [],
        fields_filled=list(outcome.fields_filled) if outcome is not None else persisted_ids,
        attachments=(
            [str(resume_id) for resume_id in outcome.attachments] if outcome is not None else []
        ),
        screenshots=list(outcome.screenshots) if outcome is not None else [],
    )


def _exclusive_browser_action(fn: Any) -> Any:
    """Serialize browser writes and refuse while the candidate owns control."""
    import inspect
    from functools import wraps

    signature = inspect.signature(fn)

    @wraps(fn)
    async def guarded(*args: Any, **kwargs: Any) -> Any:
        bound = signature.bind(*args, **kwargs)
        request = bound.arguments["request"]
        registry = bound.arguments.get("registry") or get_run_registry(request)
        application_id = ApplicationId(bound.arguments["application_id"])
        async with registry.submit_guard(application_id):
            settings = getattr(request.app.state, "settings", None)
            if settings is not None and fn.__name__ == "start_application":
                await StopPolicy.from_settings(settings).refuse_if_stopped(
                    candidate_id=bound.arguments["principal"].candidate_id,
                    clock=bound.arguments["clock"],
                    events=bound.arguments["event_bus"],
                    counter=metrics.SYSTEM_STOPS,
                    trace_id=trace_id_of(request),
                    application_id=application_id,
                )
            if settings is not None:
                from app.infrastructure.browser.execution_lease import SqlBrowserExecutionLease
                from app.infrastructure.db.engine import build_engine

                if not hasattr(request.app.state, "browser_worker_id"):
                    request.app.state.browser_worker_id = str(uuid.uuid4())
                principal = bound.arguments["principal"]
                engine = build_engine(settings)
                try:
                    acquired = await SqlBrowserExecutionLease(engine).acquire(
                        str(application_id),
                        str(principal.candidate_id),
                        request.app.state.browser_worker_id,
                    )
                    if not acquired:
                        return _no_application(request, str(application_id))
                finally:
                    await engine.dispose()
            entry = registry.get(application_id)
            if entry is not None and entry.control_owner is not None:
                raise NeedsUserActionError(
                    "The candidate holds browser control; hand it back before agent actions"
                )
            try:
                return await fn(*args, **kwargs)
            finally:
                if settings is not None and registry.get(application_id) is None:
                    cleanup_engine = build_engine(settings)
                    try:
                        await SqlBrowserExecutionLease(cleanup_engine).release(
                            str(application_id),
                            str(principal.candidate_id),
                            request.app.state.browser_worker_id,
                        )
                    finally:
                        await cleanup_engine.dispose()

    return guarded


@router.post(
    "/{application_id}/start",
    response_model=StartResponse,
    summary="Open the application form and fill it",
    responses={status.HTTP_404_NOT_FOUND: {"description": "No such application"}},
)
@_exclusive_browser_action
async def start_application(
    application_id: str,
    body: StartRequest | None = None,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    ids: IdGenerator = Depends_ids,
    registry: RunRegistry = Depends_run_registry,
    event_bus: EventBus = Depends_event_bus,
    clock: Clock = Depends_clock,
) -> StartResponse | JSONResponse:
    """Start the run and fill the form to the review page.

    A run the process still holds is reused; one that a
    restart lost is opened again from the job's application
    URL. The walk stops at the review page in every mode -
    no endpoint fills past review, and only the submit
    endpoint may click the submit control.

    `dry_run` is the candidate's own switch for this run
    and nothing more. It asks the engine to stop at the
    review page with the pre-submit screenshot and to end
    the run in `DRY_RUN_COMPLETED`, which no endpoint can
    submit from. Asking for a dry run on an application
    that already holds a dry run's evidence *re-runs* it
    rather than replaying the artifact: the candidate has
    seen those screenshots, and what a start means now is
    the run itself.
    """
    candidate_id = _candidate(principal)
    # The third stop check, the one in front of the browser. A run launched
    # here is a run no queue ever held, so it has not passed the worker's
    # gate, and this endpoint is where a candidate's own click would
    # otherwise open a browser on a stopped system. The question is asked
    # before the transaction is even opened - a stopped system spends
    # nothing and opens nothing - and it is asked live, of the same two
    # paths the worker and the submit path stat, so this answer cannot
    # drift from the one the dashboard banner shows. The refusal is
    # recorded (`system.stopped`, counted under its trigger) inside
    # `refuse_if_stopped` before it is raised, which is what keeps the
    # check to these lines and keeps the check impossible to forget.
    await StopPolicy.from_settings(request.app.state.settings).refuse_if_stopped(
        candidate_id=candidate_id,
        clock=clock,
        events=event_bus,
        counter=metrics.SYSTEM_STOPS,
        trace_id=trace_id_of(request),
        application_id=ApplicationId(application_id),
    )
    dry_run = bool(body.dry_run) if body is not None else False
    async with uow:
        record = await _record(uow, candidate_id, application_id)
        if record is None:
            return _no_application(request, application_id)
        job = await _job(uow, candidate_id, str(record.job_id))
        entry = registry.get(record.id)
        if _holds_a_dry_run(entry):
            assert entry is not None  # `_holds_a_dry_run` says so only of a held run
            await _release_the_dry_run(registry, record.id, entry)
            entry = None
        engine = await _engine(
            uow=uow,
            request=request,
            job=job,
            candidate_id=candidate_id,
            target_host=_host_of(job.apply_url or ""),
        )
        # Where the run stands after the start, so the fill below asserts the
        # status the start reached rather than the row's from before it. One
        # request is one run, and the two use cases in it are one walk.
        planned_status = record.status
        if entry is None:
            started = await StartApplicationUseCase(engine).execute(
                _execution_request(
                    record=record,
                    job=job,
                    ids=ids,
                    resumes=await _resumes(uow, candidate_id),
                    user_answers=await _user_answers(uow, candidate_id, record.id),
                    url=job.apply_url or "",
                    dry_run=dry_run,
                )
            )
            planned_status = started.status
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
                dry_run=dry_run,
                status=planned_status,
            ),
            run=entry.run,
        )
        entry.outcome = filled
        await _persist_plan(uow, record=record, plan=filled.plan, ids=ids)
        if (
            record.mode is OperationMode.AUTOPILOT
            and filled.status is ApplicationStatus.READY_FOR_REVIEW
            and entry.run is not None
        ):
            # The run reached its review page with no human to hand it to:
            # the standing opt-in, not a click, is the authorization a mode
            # of this kind carries. The same controller guards the click -
            # policy re-read, daily cap, audit receipts - exactly as it does
            # for a human submit, and the stop gate is asked again here, one
            # more time, in front of the browser.
            await StopPolicy.from_settings(request.app.state.settings).refuse_if_stopped(
                candidate_id=candidate_id,
                clock=clock,
                events=event_bus,
                counter=metrics.SYSTEM_STOPS,
                trace_id=trace_id_of(request),
                application_id=record.id,
            )
            from app.application.application.autopilot import AutopilotPolicy
            from app.infrastructure.application.autopilot_log import (
                SqlAutopilotEventLog,
            )
            from app.infrastructure.db.engine import build_engine
            from app.interfaces.api.submission_policy import submission_policy_check

            applications = _repositories(uow).applications
            audit_engine = build_engine(request.app.state.settings)
            try:
                submit = SubmitApplicationUseCase(
                    repository=applications,
                    state_machine=ApplicationStateMachineAdapter(applications),
                    events=event_bus,
                    clock=clock,
                    check_policy=submission_policy_check(
                        request=request, uow=uow, candidate_id=candidate_id
                    ),
                    autopilot=AutopilotPolicy.from_settings(request.app.state.settings),
                    autopilot_log=SqlAutopilotEventLog(audit_engine),
                )
                guard = registry.submit_guard(record.id)
                try:
                    async with guard:
                        await submit.execute(
                            SubmissionRequest(
                                application_id=record.id,
                                candidate_id=candidate_id,
                                job_id=record.job_id,
                                mode=record.mode,
                                job=job,
                                outcome=filled,
                                run=entry.run,
                                approval=None,
                                resume_id=filled.plan.resume_id,
                                trace_id=trace_id_of(request),
                                submit_guard=guard,
                                authorize=None,
                            )
                        )
                except (NeedsUserActionError, PermanentError):
                    # A refusal is already receipted in the audit log and a
                    # question for the human is already a pause; the response
                    # below says where the run actually stands.
                    pass
                record = await _record(uow, candidate_id, application_id) or record
            finally:
                await audit_engine.dispose()
        await uow.commit()
        return _start_response(record, entry)


@router.post(
    "/{application_id}/pause",
    response_model=PausePayload,
    summary="Surface the browser window for the candidate",
    responses={status.HTTP_404_NOT_FOUND: {"description": "No such application"}},
)
@_exclusive_browser_action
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
@_exclusive_browser_action
async def resume_application(
    application_id: str,
    body: ResumeRequest,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    ids: IdGenerator = Depends_ids,
    registry: RunRegistry = Depends_run_registry,
    spent: SpentResumeTokens = Depends_spent_tokens,
) -> StartResponse | JSONResponse:
    """Continue a paused run from its checkpoint.

    The pause's own token authorises the resume, and the
    answers travel by field id. The run continues from the
    checkpoint - never from the first page - so a resumed
    step cannot re-fill what it already filled.

    A token authorises one resume. The spent set refuses a replay - the
    code it carried was typed once, and a second resume would type it
    again - and the pause the resume consumed is cleared from the run, so
    the next `/pause` issues a fresh token for wherever the run stands now
    rather than handing out one already honoured.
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
        spent.guard(body.token)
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
        # token for a wall the candidate already cleared. The token goes into
        # the spent set, and the run's own reference to the pause goes away -
        # otherwise `_pause_of` would keep answering from a pause nobody is
        # waiting on any more, spent token and all.
        entry.pause = None
        entry.run = replace(entry.run, pause=None)
        spent.spend(body.token)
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


@router.get("/{application_id}/submission-preview")
@_exclusive_browser_action
async def get_submission_preview(
    application_id: str,
    *,
    request: Request,  # noqa: ARG001 — used by the browser ownership decorator
    resume_id: str | None = None,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    registry: RunRegistry = Depends_run_registry,
    clock: Clock = Depends_clock,
    signer: TokenSigner = Depends_signer,
) -> dict[str, Any]:
    from app.interfaces.api.submission_preview import final_snapshot, preview_token

    candidate = _candidate(principal)
    async with uow:
        record = await _record(uow, candidate, application_id)
        if record is None:
            raise PermanentError("The application is unavailable.")
        snapshot = await final_snapshot(
            record=record,
            job=await _job(uow, candidate, str(record.job_id)),
            entry=registry.get(record.id),
            resumes=await _resumes(uow, candidate),
            resume_id=resume_id,
        )
        return {"snapshot": snapshot, "preview_token": preview_token(snapshot, clock.now(), signer)}


@router.post(
    "/{application_id}/approve",
    response_model=ApproveResponse,
    summary="Record the candidate's submission authorization",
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
    clock: Clock = Depends_clock,
    signer: TokenSigner = Depends_signer,
) -> ApproveResponse | JSONResponse:
    """Record the candidate's explicit decision about an application.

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
        authorization_id = None
        if body.approved:
            from app.domain.application.authorization import snapshot_hash
            from app.infrastructure.application.submission_authorization import (
                SqlSubmissionAuthorizer,
            )
            from app.infrastructure.db.engine import build_engine
            from app.interfaces.api.submission_preview import final_snapshot, verify_preview

            snapshot = await final_snapshot(
                record=record,
                job=await _job(uow, candidate_id, str(record.job_id)),
                entry=entry,
                resumes=await _resumes(uow, candidate_id),
                resume_id=body.resume_id,
            )
            verify_preview(body.preview_token, snapshot, clock.now(), signer)
            engine = build_engine(request.app.state.settings)
            try:
                grant = await SqlSubmissionAuthorizer(engine).issue(
                    str(candidate_id), application_id, snapshot_hash(snapshot), clock.now()
                )
                authorization_id = grant.id
            finally:
                await engine.dispose()
        if not body.approved:
            from app.infrastructure.application.submission_authorization import (
                SqlSubmissionAuthorizer,
            )
            from app.infrastructure.db.engine import build_engine

            engine = build_engine(request.app.state.settings)
            try:
                await SqlSubmissionAuthorizer(engine).revoke_application(
                    application_id, str(candidate_id)
                )
            finally:
                await engine.dispose()
        decision = ApprovalDecision(
            approved=body.approved,
            eeo_legal=body.eeo_legal,
            notes=body.notes,
            source=body.source,
        )
        entry.approval = decision
        await uow.commit()
        return ApproveResponse(
            application_id=str(record.id),
            approved=decision.approved,
            eeo_legal=decision.eeo_legal,
            authorization_id=authorization_id,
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
    summary="Put a failed, blocked or uncertain application back in the queue",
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
    submit crashed - or a `SUBMISSION_UNCERTAIN` one whose outcome nobody
    knows - goes back to `READY_FOR_REVIEW`. Neither goes straight to
    `SUBMITTING`, because a retry must not be able to re-enter the one status
    that leads to submission without passing review again. Every other status,
    `SUBMITTED` and `EXPIRED` included, is refused with the status it is in.

    From `SUBMISSION_UNCERTAIN` this is the *fresh review cycle*, and it is
    the candidate's: nothing in this system retries a submission on its own,
    which is a stronger claim than it sounds. The two statuses a retry can
    leave are the two where the run already went out once, and "nobody knows
    what happened" is exactly the state in which an automatic second attempt
    would be at best a guess and at worst a second form at the employer. The
    candidate asks for the cycle; the endpoint applies it.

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


#: Why the audit trail says a submission moved to `SUBMITTED` here.
#:
#: The artefact itself is durable evidence and lives in
# `confirmation_evidence` on the row; the event carries the fact that the
# candidate supplied it, which is the part that makes the transition
# meaningful - and it keeps their prose out of the bus, where the pause
# routes already keep one-time codes out.
CONFIRMED_BY_CANDIDATE: str = "the candidate supplied a confirmation artefact"


@router.post(
    "/{application_id}/confirm-submission",
    response_model=SubmitResponse,
    summary="Record the candidate's own confirmation of an uncertain submission",
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "No such application"},
        HTTP_422: {"description": "Confirming is not legal from this status or mode"},
    },
)
async def confirm_submission(
    application_id: str,
    body: ConfirmSubmissionRequest,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    event_bus: EventBus = Depends_event_bus,
    clock: Clock = Depends_clock,
) -> SubmitResponse | JSONResponse:
    """Turn `SUBMISSION_UNCERTAIN` into `SUBMITTED`, on the candidate's word.

    This is the recovery path for the honest status the submission use case
    leaves behind when the vendor's confirmation could not be verified. It is
    deliberately *not* an inference: the browser already said it could not
    confirm, which is why the application is here, so this endpoint will not
    look at the page at all. What it records is what the candidate carries
    in - the artefact the request body requires - and the write goes through
    the same compare-and-set the submission controller uses, so `SUBMITTED`
    lands together with its proof or not at all.

    The complementary edge is `/retry`, which returns the application to
    review instead: two questions, asked by the candidate's own request -
    "I know it went out" or "let me look again" - and no third answer that
    claims one of them happened on its own.
    """
    candidate_id = _candidate(principal)
    async with uow:
        record = await _record(uow, candidate_id, application_id)
        if record is None:
            return _no_application(request, application_id)
        if record.status is ApplicationStatus.SUBMITTED:
            # Already confirmed, whichever way it got there: a second call is
            # a replay of something that already happened, answered the way
            # `/submit` answers its replay.
            return _duplicate_submission(record)
        previous = record.status
        if previous is not ApplicationStatus.SUBMISSION_UNCERTAIN:
            # Exactly one status may be confirmed, and it is the one the
            # engine left when it refused to guess. From `SUBMITTING` the
            # answer is still in flight, and from `READY_FOR_REVIEW` nothing
            # has gone out at all: confirming either would be the inference
            # this endpoint exists to refuse.
            raise PermanentError(
                "submission confirmation is only possible while an application is "
                f"SUBMISSION_UNCERTAIN; this one is {previous.value}",
                details={"application_id": application_id, "current_status": previous.value},
            )
        assert_mode_allows_submission(record.mode)
        # `next_status` is the only place a transition is computed, so it is
        # what names the destination this edge leads to.
        target = next_status(previous, ApplicationEvent.SUBMISSION_CONFIRMED)
        confirmed_at = _utc(body.confirmed_at or clock.now())
        evidence = {
            # Provenance is the candidate, on the request, always. Nothing
            # here was read from the page: that read already failed, and a
            # value inferred from it after the fact would be the guess
            # `SUBMISSION_UNCERTAIN` exists to refuse.
            "provenance": "user-provided",
            "text": body.artefact,
            "url": (body.url or "").strip(),
            "captured_at": confirmed_at.isoformat(),
            "screenshot": "",
        }
        won = await _repositories(uow).applications.compare_and_set_submitted(
            record.id,
            expected_status=previous,
            submission_token=record.submission_token,
            confirmation=evidence,
        )
        if not won:
            latest = await _record(uow, candidate_id, application_id)
            if latest is not None and latest.status is ApplicationStatus.SUBMITTED:
                return _duplicate_submission(latest)
            raise PermanentError(
                "the application is no longer awaiting a submission confirmation",
                details={
                    "application_id": application_id,
                    "status": None if latest is None else latest.status.value,
                },
            )
        await event_bus.publish(
            DomainEvent(
                name=APPLICATION_STATUS_CHANGED,
                occurred_at=clock.now(),
                candidate_id=candidate_id,
                payload={
                    "application_id": str(record.id),
                    "event": ApplicationEvent.SUBMISSION_CONFIRMED.value,
                    "previous": previous.value,
                    "current": target.value,
                    "mode": record.mode.value,
                    "reason": CONFIRMED_BY_CANDIDATE,
                },
                trace_id=trace_id_of(request),
                application_id=record.id,
            )
        )
        await uow.commit()
        return SubmitResponse(
            application_id=str(record.id),
            status=ApplicationStatus.SUBMITTED.value,
            submitted=True,
            duplicate=False,
            confirmation=ConfirmationPayload(
                url=evidence["url"],
                captured_at=confirmed_at,
                text=evidence["text"],
                screenshot="",
            ),
        )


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
    summary="Submit after explicit authorization, once, with proof",
    responses={status.HTTP_404_NOT_FOUND: {"description": "No such application"}},
)
@_exclusive_browser_action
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
    """Submit the explicitly authorized application (spec §53, §54).

    Three things stand between this endpoint and a double submit, and
    all three are needed:

    * the request carries its own candidate authorization, so an
      authorization recorded by an earlier call authorises nothing;
    * the click is serialised per application (`RunRegistry.submit_guard`)
      and held across the commit, so a second submit that arrives while
      the first is still clicking waits and then reports `duplicate`
      instead of clicking beside it;
    * the status change itself is a compare-and-set on the submission
      token, which is the second line of defence: a second submit -
      concurrent or replayed - updates zero rows.

    The key is `Idempotency-Key`, required by the middleware, so a
    replay answers the recorded result rather than reaching here at all.

    The browser is released *after* the commit decides. A close that
    raises - `BrowserManager.close` refuses an incomplete shutdown - is
    suppressed and logged, because letting it escape here would roll
    back a row the employer already holds and turn a submitted
    application into a 503.
    """
    candidate_id = _candidate(principal)
    async with uow:
        record = await _record(uow, candidate_id, application_id)
        if record is None:
            return _no_application(request, application_id)
        if record.status is ApplicationStatus.SUBMITTED:
            # The browser that submitted it is gone, so a second submit
            # has nothing left to click. The answer the use case gives
            # for the same state - `duplicate` - is the answer here, so
            # a caller pressing Submit again is told the application is
            # already with the employer instead of being told there is
            # no form.
            return _duplicate_submission(record)
        # The mode ladder first, so a prepare-only or fill-only run is told
        # exactly what it may not do rather than that it has nothing to submit.
        assert_mode_allows_submission(record.mode)
        entry = registry.get(record.id)
        if entry is None or entry.outcome is None:
            raise PermanentError(
                "the application has no filled form to submit",
                details={"application_id": application_id},
            )
        # The live run, not the row, is asked next. The row says what the
        # application may become; the run says what the browser can do right
        # now, and a submit is a click through whichever browser that is.
        _refuse_unless_the_run_may_submit(entry)
        job = await _job(uow, candidate_id, str(record.job_id))
        approval = _approval_of(body)
        applications = _repositories(uow).applications
        if not body.authorization_id:
            raise NeedsUserActionError(
                "Review the final application preview and confirm this submission."
            )
        from app.interfaces.api.submission_policy import submission_policy_check

        async def authorize_click(_submission: SubmissionRequest) -> None:
            from app.domain.application.authorization import snapshot_hash
            from app.infrastructure.application.submission_authorization import (
                SqlSubmissionAuthorizer,
            )
            from app.infrastructure.db.engine import build_engine
            from app.interfaces.api.submission_preview import final_snapshot

            snapshot = await final_snapshot(
                record=record,
                job=job,
                entry=entry,
                resumes=await _resumes(uow, candidate_id),
                resume_id=body.resume_id,
            )
            engine = build_engine(request.app.state.settings)
            try:
                await SqlSubmissionAuthorizer(engine).claim(
                    body.authorization_id or "",
                    str(candidate_id),
                    application_id,
                    snapshot_hash(snapshot),
                    clock.now(),
                )
            finally:
                await engine.dispose()
            from app.domain.connections.capability import ServiceType
            from app.interfaces.api.capabilities import connection_authorizer

            await connection_authorizer(request, candidate_id, ServiceType.BROWSER, get_uow)()

        use_case = SubmitApplicationUseCase(
            repository=applications,
            state_machine=ApplicationStateMachineAdapter(applications),
            events=event_bus,
            clock=clock,
            check_policy=submission_policy_check(
                request=request, uow=uow, candidate_id=candidate_id
            ),
        )
        guard = registry.submit_guard(record.id)
        # The guard is taken here, one level outside the click, and held
        # across the commit. Inside it a second submit reads the row *after*
        # the first one finished and answers `duplicate`; outside it only the
        # middleware's replay would catch a request that arrived while the
        # first was still clicking.
        async with guard:
            try:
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
                        resume_id=(
                            ResumeId(body.resume_id) if body.resume_id is not None else None
                        ),
                        trace_id=trace_id_of(request),
                        submit_guard=guard,
                        authorize=authorize_click,
                    )
                )
            except NeedsUserActionError:
                # The candidate still has a question to answer, so the run
                # stays open: the form they have to fill in is in its browser,
                # and closing it would take away the only way to answer.
                await uow.commit()
                raise
            except BaseException:
                # Anything else has already been recorded on the row - a
                # vendor-side failure lands in `FAILED` with its evidence
                # (spec §44) - and the commit is what makes that record real.
                # Without it the transaction is rolled back on the way out and
                # the application stays reviewable for something that never
                # reached the employer.
                await uow.commit()
                await _release_the_run(registry, record.id, entry)
                raise
            # Success, uncertainty and a duplicate are all answers, and all
            # three are the end of this run. The commit decides *first*: a
            # close that raises must not roll back a row the employer already
            # holds, and the close is suppressed and logged rather than
            # allowed to turn a submission into a 503.
            try:
                await uow.commit()
            finally:
                await _release_the_run(registry, record.id, entry)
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
    if record.plan_snapshot:
        plan = PlanPayload.model_validate(dict(record.plan_snapshot))
        saved = {row.field_id: row for row in rows}
        for field in plan.fields:
            row = saved.get(field.field_id)
            if row is not None:
                field.answer = row.value or ""
                if row.edited_by_user:
                    field.origin = restored_review_origin(row.origin)
        return plan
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
                origin=restored_review_origin(row.origin),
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
