"""Application execution: driving a plan into a live form (spec §29, §30, §43).

This is where a reviewable `ApplicationPlan` stops being data and becomes
keystrokes. The pipeline is deliberately linear and every stage is
checkpointed separately, because an application is long enough that
something will interrupt it - the candidate, the vendor, the network - and a
run that cannot be resumed is a run that asks the candidate the same
questions twice:

    navigate -> detect auth -> extract -> plan -> fill -> step -> review

Four properties are load-bearing, and each is enforced structurally rather
than by convention:

* **A status changes only through the transition table.** Every status write
  goes through `next_status` *and* the injected `ApplicationStateMachine`,
  and the two results are cross-checked: a machine built on a different table
  fails loudly here instead of letting an application sit in a status the
  table forbids. Nothing in this module assigns `applications.status`.
* **The mode is a ladder, and the engine sits on the rung below submitting.**
  `SEARCH_ONLY` and `PREPARE_ONLY` never open a browser: the gate runs
  before the session factory is touched, so "no browser" is a property of the
  code path rather than a promise. The engine then has **no submit path in
  any mode** - it advances only when a page offers a next control and no
  submit control, and it stops at the review page. `FILL_ONLY` and
  `REVIEW_AND_SUBMIT` therefore leave the same filled page in front of the
  candidate, and the only difference between them is
  `FillOutcome.can_submit`, which the submission controller checks against
  the mode gate again before it clicks anything.
* **Every step is checkpointed.** `browser_sessions.checkpoint` is written
  after each phase, carrying the step, the URL, the phase and the fields
  already filled, so a resume continues from the position instead of
  replaying the flow.
* **A resume is a return, not a restart.** On resume the engine navigates to
  the checkpoint's URL only when the browser is somewhere else, so a pause
  on step 2 never sends the candidate back to step 1.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from typing import Any, Final, Protocol, runtime_checkable
from urllib.parse import urlparse

from app.application.application.autopilot import AutopilotEventLog
from app.application.application.complexity import ATSSignals, ComplexityEstimate
from app.application.application.email_verification import VerificationMailbox
from app.application.application.interrupts import (
    ExecutionCheckpoint,
    ExecutionPhase,
    InterruptContext,
    Pause,
    PauseKind,
    ResumeInput,
    TokenSigner,
    detect_page_interrupt,
    detect_unresolved_questions,
    fill_stored_credential,
)
from app.application.application.planner import (
    ApplicationPlan,
    ApplicationPlanner,
    FieldOrigin,
    PlannedField,
    mode_allows_submission,
)
from app.domain.application.state_machine import (
    ApplicationEvent,
    can_transition,
    next_status,
)
from app.domain.application_answer.unmatched import UnmatchedQuestionStore
from app.domain.common.clock import Clock, IdGenerator
from app.domain.common.errors import BlockedError, NeedsUserActionError, PermanentError
from app.domain.common.ids import ApplicationId, CandidateId, JobId, ResumeId, SessionId
from app.domain.common.text_norm import stable_hash
from app.domain.job.job import Job
from app.domain.ports import (
    ApplicationField,
    ApplicationForm,
    ApplicationStateMachine,
    ApplicationStatus,
    ATSAdapter,
    BrowserSession,
    CredentialStore,
    DomainEvent,
    Event,
    EventBus,
    FieldKind,
    InterruptReason,
    OperationMode,
)
from app.domain.resume.resume import Resume

# ---------------------------------------------------------------------------
# Event names
# ---------------------------------------------------------------------------

#: The spec §59 dotted vocabulary. Mirrored from
#: `infrastructure.events.bus.EventName`, which this layer may not import: the
#: wire names have to be written down here as well, or a subscriber has to
#: guess what this engine emits.
APPLICATION_STATUS_CHANGED: Final[str] = "application.status_changed"
APPLICATION_INTERRUPTED: Final[str] = "application.interrupted"
APPLICATION_NEEDS_INPUT: Final[str] = "application.needs_input"
APPLICATION_RESUMED: Final[str] = "application.resumed"

# ---------------------------------------------------------------------------
# Mode ladder
# ---------------------------------------------------------------------------

#: The modes that may open a browser at all.
#:
#: An allow-list, for the same reason `SUBMITTING_MODES` is one in the state
#: machine: `SEARCH_ONLY` and `PREPARE_ONLY` are absent, so a mode added later
#: is refused until somebody deliberately widens this set, instead of
#: silently gaining a browser.
BROWSER_MODES: Final[frozenset[OperationMode]] = frozenset(
    {OperationMode.FILL_ONLY, OperationMode.REVIEW_AND_SUBMIT, OperationMode.AUTOPILOT}
)

#: The events that carry a discovered application to `PREPARING`.
#:
#: Planning, gathering, generating and validating are all answer work over the
#: CV and the posting; none of them needs a browser. `START_PREPARING` is the
#: event that says the page work is about to begin.
PLANNING_EVENTS: Final[tuple[ApplicationEvent, ...]] = (
    ApplicationEvent.START_PLANNING,
    ApplicationEvent.START_GATHERING,
    ApplicationEvent.START_GENERATING,
    ApplicationEvent.START_VALIDATING,
    ApplicationEvent.START_PREPARING,
)

#: The event that hands a filled form to the human.
READY_FOR_REVIEW_EVENT: Final[ApplicationEvent] = ApplicationEvent.READY_FOR_REVIEW

#: The event that ends a dry run at the review page.
#:
#: Its target is a status outside `SUBMITTABLE_STATES`, which is the whole
#: point: a dry run stops where the candidate would review, without ever
#: reaching the status the submit gate reads. No branch in this module -
#: or anywhere else - clicks a vendor's submit control on this path.
DRY_RUN_COMPLETED_EVENT: Final[ApplicationEvent] = ApplicationEvent.DRY_RUN_COMPLETED

#: Origins whose value the engine types itself. Everything else is either a
#: generated answer - filled in its own phase, after the deterministic ones -
#: or the candidate's business.
_DETERMINISTIC_ORIGINS: Final[frozenset[FieldOrigin]] = frozenset(
    {
        FieldOrigin.PROFILE,
        FieldOrigin.CV_FACT,
        FieldOrigin.USER_PROVIDED,
        FieldOrigin.PREVIOUS_ANSWER,
    }
)

#: The single generated origin, kept apart so that the run's own order makes
#: the provenance visible: checkable values go in first, model-written text
#: last, where a reviewer reads it hardest.
_GENERATED_ORIGIN: Final[FieldOrigin] = FieldOrigin.GENERATED_FROM_CV_AND_JD

#: How many steps a run may walk before it is treated as a hostile flow. A
#: real multi-page application is a handful of pages; an unbounded walk means
#: the site is sending the browser in circles, and it would fill the same
#: pages forever.
MAX_STEPS: Final[int] = 25


def assert_mode_may_browse(mode: OperationMode) -> None:
    """Refuse every mode that must never open a browser.

    Called before the session factory is touched, so `SEARCH_ONLY` and
    `PREPARE_ONLY` are structurally unable to start a browser rather than
    merely choosing not to.
    """
    if mode in BROWSER_MODES:
        return
    permitted = (
        "plan an application for review"
        if mode is OperationMode.PREPARE_ONLY
        else "discover and score jobs"
    )
    raise PermanentError(
        f"{mode.value} mode does not open a browser: it may only {permitted}",
        details={
            "mode": mode.value,
            "browser_modes": sorted(allowed.value for allowed in BROWSER_MODES),
        },
    )


# ---------------------------------------------------------------------------
# Ports the engine needs
# ---------------------------------------------------------------------------


class BrowserDriver(BrowserSession):
    """`BrowserSession` plus the page the ATS adapters speak to.

    The adapters are vendor knowledge expressed against a live page (spec
    §24), so the engine needs the page itself and not only the port's
    field-level verbs. The requirement is declared rather than assumed, so a
    session that cannot hand over a page is a wiring error the caller can see
    instead of a failure half-way down a form.
    """

    @property
    def page(self) -> Any:
        """The live page object."""
        ...


@runtime_checkable
class BrowserSessionFactory(Protocol):
    """Opens the browser for one run.

    A protocol rather than a bare callable so the engine can be handed a
    factory that also records what it opened - which is how a test proves a
    `SEARCH_ONLY` run never touched a browser.
    """

    async def open(self) -> BrowserSession:
        """Open a session, or raise when one cannot be opened."""
        ...


@runtime_checkable
class ATSResolver(Protocol):
    """Resolves the adapter for a URL.

    Narrower than the `Registry` port on purpose: the engine needs to know
    which adapter handles this URL and nothing else about the plugin registry
    it happens to live in.
    """

    def ats_for(self, url: str) -> ATSAdapter | None:
        """The adapter for `url`, or None when nothing claims it."""
        ...


@runtime_checkable
class SessionCheckpointStore(Protocol):
    """Durable execution position (`browser_sessions.checkpoint`).

    Declared here because the execution engine is the only writer. The SQL
    implementation over the existing column belongs to the persistence layer;
    this port keeps the *shape* of what is stored with the code that decides
    what it means.
    """

    async def save(self, checkpoint: ExecutionCheckpoint) -> None:
        """Record a position, replacing the previous one."""
        ...

    async def load(
        self, *, application_id: ApplicationId, session_id: SessionId
    ) -> ExecutionCheckpoint | None:
        """The last recorded position, or None for a run that never started."""
        ...


# ---------------------------------------------------------------------------
# Requests and outcomes
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ExecutionRequest:
    """Everything one execution needs, and nothing it may obtain for itself.

    `status` is re-asserted by the caller from Postgres rather than taken from
    a checkpoint: graph state is a cache of position and the database is the
    truth (spec §29). `form` lets a prepare-only run plan a form that was
    extracted without a browser, which is the only way `PREPARE_ONLY` can
    produce a plan at all.

    `dry_run` is the candidate's own choice for this run and nothing global:
    it asks the engine to stop at the review page with the pre-submit
    screenshot instead of handing back a form a submit may be issued against.
    It is a per-request flag, so worker and batch runs are unaffected by it.
    """

    application_id: ApplicationId
    candidate_id: CandidateId
    job_id: JobId
    session_id: SessionId
    job: Job
    url: str
    mode: OperationMode
    status: ApplicationStatus = ApplicationStatus.DISCOVERED
    form: ApplicationForm | None = None
    resumes: Sequence[Resume] = ()
    user_answers: Mapping[str, str] = field(default_factory=dict)
    signals: ATSSignals | None = None
    resume: ResumeInput | None = None
    trace_id: str | None = None
    dry_run: bool = False


@dataclass(frozen=True, slots=True)
class StartedRun:
    """A run that has opened a browser and reached its first step.

    Carrying the session, the adapter and the checkpoint is what lets the
    same object be handed straight to the fill use case - and, after a pause,
    handed back to it as the resume.
    """

    session: BrowserSession
    driver: BrowserDriver
    adapter: ATSAdapter
    checkpoint: ExecutionCheckpoint
    form: ApplicationForm
    plan: ApplicationPlan
    pause: Pause | None = None


@dataclass(frozen=True, slots=True)
class StartOutcome:
    """What starting an application produced.

    `run` is None exactly when no browser was opened, so a caller can tell a
    prepare-only run from a paused one without inspecting the mode.
    """

    application_id: ApplicationId
    status: ApplicationStatus
    mode: OperationMode
    plan: ApplicationPlan
    opened_browser: bool
    events: tuple[DomainEvent, ...] = ()
    run: StartedRun | None = None
    pause: Pause | None = None


@dataclass(frozen=True, slots=True)
class FillOutcome:
    """What filling a form produced, or why it stopped.

    `can_submit` is the only difference between a fill-only run and a
    review-and-submit one: both leave the same filled page in front of the
    candidate, and the submission controller re-checks the mode gate before it
    clicks anything.

    `dry_run` records what the run was asked to do, and a dry run's status is
    `DRY_RUN_COMPLETED` - so `can_submit` is false for it twice over: the mode
    gate and the status. The flag is what lets an API answer "this was a dry
    run" with the run's own word instead of inferring it from the status.
    """

    application_id: ApplicationId
    candidate_id: CandidateId
    job_id: JobId
    status: ApplicationStatus
    mode: OperationMode
    plan: ApplicationPlan
    checkpoint: ExecutionCheckpoint
    steps_filled: tuple[int, ...] = ()
    fields_filled: tuple[str, ...] = ()
    attachments: tuple[ResumeId, ...] = ()
    screenshots: tuple[str, ...] = ()
    events: tuple[DomainEvent, ...] = ()
    pause: Pause | None = None
    dry_run: bool = False

    @property
    def is_paused(self) -> bool:
        """Whether the run stopped for the candidate rather than at review."""
        return self.pause is not None

    @property
    def is_at_review(self) -> bool:
        """Whether the review page is on screen with the form filled."""
        return self.status is ApplicationStatus.READY_FOR_REVIEW and not self.is_paused

    @property
    def can_submit(self) -> bool:
        """Whether this outcome may be handed to the submission controller.

        False in every mode but `REVIEW_AND_SUBMIT`, and false while a pause
        is outstanding: a form the candidate has not finished answering is not
        a submission, whatever the mode says.
        """
        return (
            not self.is_paused
            and self.status is ApplicationStatus.READY_FOR_REVIEW
            and mode_allows_submission(self.mode)
        )


@dataclass(slots=True)
class _RunState:
    """Mutable bookkeeping for one execution.

    Internal. `status` is this run's view of the transition table's result and
    is written only by `_transition`; `checkpoint_url` is where the browser
    was when a step was filled, so a pause records the page rather than the
    URL the run started from.
    """

    application_id: ApplicationId
    candidate_id: CandidateId
    job_id: JobId
    mode: OperationMode
    status: ApplicationStatus
    trace_id: str | None = None
    events: list[DomainEvent] = field(default_factory=list)
    plans: list[ApplicationPlan] = field(default_factory=list)
    fields_filled: list[str] = field(default_factory=list)
    attachments: list[ResumeId] = field(default_factory=list)
    steps_filled: list[int] = field(default_factory=list)
    screenshots: list[str] = field(default_factory=list)

    @classmethod
    def from_request(cls, request: ExecutionRequest) -> _RunState:
        return cls(
            application_id=request.application_id,
            candidate_id=request.candidate_id,
            job_id=request.job_id,
            mode=request.mode,
            status=request.status,
            trace_id=request.trace_id,
        )


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class _Walk:
    """Everything one walk of the form touches.

    Bundled so the steps do not re-thread five arguments through every method,
    and so a step cannot be handed a session from one run and a driver from
    another.
    """

    state: _RunState
    request: ExecutionRequest
    session: BrowserSession
    driver: BrowserDriver
    adapter: ATSAdapter

    @property
    def url(self) -> str:
        """Where the browser is right now."""
        return _current_url(self.driver)


class _ExecutionEngine:
    """The machinery both use cases share.

    `StartApplicationUseCase` plans and opens; `FillApplicationUseCase` fills
    and walks. They share one implementation so a fresh run, a pause and a
    resume cannot drift apart on the mode gate, the checkpoint or the
    transition table.
    """

    def __init__(
        self,
        *,
        planner: ApplicationPlanner,
        sessions: BrowserSessionFactory,
        ats: ATSResolver,
        state_machine: ApplicationStateMachine,
        events: EventBus,
        checkpoints: SessionCheckpointStore,
        clock: Clock,
        ids: IdGenerator,
        signer: TokenSigner,
        credentials: CredentialStore | None = None,
        unmatched: UnmatchedQuestionStore | None = None,
        authorize_browser: Callable[[], Awaitable[None]] | None = None,
        mailbox: VerificationMailbox | None = None,
        autopilot_log: AutopilotEventLog | None = None,
        mailbox_poll_seconds: float = 45.0,
        mailbox_poll_interval_seconds: float = 5.0,
    ) -> None:
        self._planner = planner
        self._sessions = sessions
        self._ats = ats
        self._machine = state_machine
        self._events = events
        self._checkpoints = checkpoints
        self._clock = clock
        self._ids = ids
        self._signer = signer
        self._credentials = credentials
        #: The triage queue, when the caller wired one. None means the
        #: questions are still detected and still pause the run exactly
        #: the same way - only the queueing is off, which is how a
        #: deployment that has not migrated yet behaves.
        self._unmatched = unmatched
        self._mailbox = mailbox
        self._autopilot_log = autopilot_log
        self._mailbox_poll_seconds = mailbox_poll_seconds
        self._mailbox_poll_interval = mailbox_poll_interval_seconds
        self._authorize_browser = authorize_browser

    async def _require_browser(self) -> None:
        if self._authorize_browser is not None:
            await self._authorize_browser()

    # -- start -------------------------------------------------------------

    async def start(self, request: ExecutionRequest) -> StartOutcome:
        """Plan the application and, where the mode allows it, open the form."""
        if request.mode is OperationMode.SEARCH_ONLY:
            raise PermanentError(
                "SEARCH_ONLY discovers jobs and creates no application",
                details={"mode": request.mode.value, "job_id": str(request.job_id)},
            )
        if request.mode in BROWSER_MODES:
            await self._require_browser()
            host = (urlparse(request.url).hostname or "").lower().rstrip(".")
            if host in {"linkedin.com", "linkedin.cn"} or host.endswith(
                (".linkedin.com", ".linkedin.cn")
            ):
                raise BlockedError(
                    "LinkedIn does not permit third-party browser automation. Open the job on "
                    "LinkedIn and apply there manually; this agent can still prepare CV-grounded "
                    "answers for supported external application sites.",
                    rule="linkedin_automation_prohibited",
                    details={"host": host, "manual_handoff": True},
                )
        state = _RunState.from_request(request)
        await self._advance_planning(state)
        if request.mode is OperationMode.PREPARE_ONLY:
            return await self._prepared(state, request)
        return await self._started(state, request)

    async def _prepared(self, state: _RunState, request: ExecutionRequest) -> StartOutcome:
        """The prepare-only path: a plan, and no browser.

        The plan is built from the form the caller already had. With no form
        there is nothing to plan, and the empty plan says so rather than
        inventing fields.
        """
        plan = await self._plan(request, request.form or ApplicationForm())
        state.plans.append(plan)
        await self._transition(state, READY_FOR_REVIEW_EVENT)
        return StartOutcome(
            application_id=request.application_id,
            status=state.status,
            mode=request.mode,
            plan=plan,
            opened_browser=False,
            events=tuple(state.events),
        )

    async def _started(self, state: _RunState, request: ExecutionRequest) -> StartOutcome:
        """The browsing path: open the application and reach its first step."""
        assert_mode_may_browse(request.mode)
        await self._require_browser()
        session = await self._sessions.open()
        try:
            driver = _driver_of(session)
            adapter = self._adapter_for(request.url)
            walk = _Walk(
                state=state, request=request, session=session, driver=driver, adapter=adapter
            )
            checkpoint = await self._position(walk, None, None)
            await self._require_browser()
            form = await adapter.extract_form(driver.page, step_index=checkpoint.step_index)
            pause = await self._interrupt(walk, form, checkpoint)
            if pause is not None:
                resolved = await self._try_mailbox_verification(walk, pause, checkpoint)
                if resolved is not None:
                    # The wall is answered; read the page it revealed
                    # rather than trusting that the answer worked.
                    checkpoint = resolved
                    form = await adapter.extract_form(driver.page, step_index=checkpoint.step_index)
                    pause = await self._interrupt(walk, form, checkpoint)
            plan = await self._plan_or_empty(request, form, pause)
            state.plans.append(plan)
            return StartOutcome(
                application_id=request.application_id,
                status=state.status,
                mode=request.mode,
                plan=plan,
                opened_browser=True,
                events=tuple(state.events),
                run=StartedRun(
                    session=session,
                    driver=driver,
                    adapter=adapter,
                    checkpoint=checkpoint,
                    form=form,
                    plan=plan,
                    pause=pause,
                ),
                pause=pause,
            )
        except BaseException:
            # A refusal can arrive after launch and before registry ownership.
            # Release that new session even when navigation/planning never began.
            with suppress(Exception):
                await session.close()
            raise

    # -- fill --------------------------------------------------------------

    async def fill(
        self,
        request: ExecutionRequest,
        *,
        run: StartedRun | None = None,
        pause: Pause | None = None,
    ) -> FillOutcome:
        """Fill the form, step by a step, and stop at the review page.

        `pause` is the pause being resumed, which is not always the one `run`
        carries: a start-time wall (a login, an OTP) travels on the run, while a
        question that turned up while filling is reported on the outcome and has
        to be handed back here. Either way the resume is authorised by that
        pause's own token.
        """
        assert_mode_may_browse(request.mode)
        await self._require_browser()
        state = _RunState.from_request(request)
        await self._advance_planning(state)
        resuming = pause if pause is not None else _implicit_pause(request, run)
        owned = run is None
        session = run.session if run is not None else await self._sessions.open()
        driver = _driver_of(session)
        adapter = run.adapter if run is not None else self._adapter_for(request.url)
        walk = _Walk(state=state, request=request, session=session, driver=driver, adapter=adapter)
        try:
            checkpoint = await self._position(walk, run, resuming)
            checkpoint = await self._deliver_resume_input(walk, checkpoint, resuming)
            return await self._walk(walk, checkpoint)
        finally:
            if owned:
                await session.close()

    async def _walk(self, walk: _Walk, checkpoint: ExecutionCheckpoint) -> FillOutcome:
        """One step at a time, checkpointing after each phase.

        This is the only loop that drives the browser and it has no submit
        branch: a page that offers a submit control ends the walk, in every
        mode. What the walk does *at* that page is what separates a dry run
        from an ordinary one, and the difference is only where the run comes
        to rest - the dry run transitions to `DRY_RUN_COMPLETED`, a status
        nothing can submit from, and keeps the review screenshot it captured
        on the way in. Neither branch clicks the submit control.
        """
        for _ in range(MAX_STEPS):
            checkpoint, finished = await self._step(walk, checkpoint)
            if finished is not None:
                return finished
            if checkpoint.phase is ExecutionPhase.AT_REVIEW:
                if walk.request.dry_run:
                    await self._transition(walk.state, DRY_RUN_COMPLETED_EVENT)
                elif walk.state.status is not ApplicationStatus.READY_FOR_REVIEW:
                    await self._transition(walk.state, READY_FOR_REVIEW_EVENT)
                return self._outcome(walk, checkpoint)
        raise PermanentError(
            "the application flow never reached a review page",
            details={
                "steps_walked": MAX_STEPS,
                "url": checkpoint.url,
                "ats_name": checkpoint.ats_name,
            },
        )

    async def _step(
        self, walk: _Walk, checkpoint: ExecutionCheckpoint
    ) -> tuple[ExecutionCheckpoint, FillOutcome | None]:
        """One page: interrupt, plan, fill, move on - or stop the run.

        Returns the position the next step starts from, plus an outcome when
        this step is where the run ended.
        """
        await self._require_browser()
        form = await walk.adapter.extract_form(walk.driver.page, step_index=checkpoint.step_index)
        pause = await self._interrupt(walk, form, checkpoint)
        if pause is not None:
            resolved = await self._try_mailbox_verification(walk, pause, checkpoint)
            if resolved is not None:
                # The wall is answered; read the page it revealed rather
                # than trusting that the answer worked.
                checkpoint = resolved
                form = await walk.adapter.extract_form(
                    walk.driver.page, step_index=checkpoint.step_index
                )
                pause = await self._interrupt(walk, form, checkpoint)
            if pause is not None:
                return checkpoint, await self._paused(walk, pause, checkpoint)
        plan = await self._plan(walk.request, form)
        walk.state.plans.append(plan)
        answered = _candidate_answers(walk.request)
        await self._fill_candidate_answers(walk, form, plan, answered)
        unresolved = await detect_unresolved_questions(
            _plan_without(plan, answered),
            form,
            context=self._context(walk, checkpoint.step_index),
            ids=self._ids,
            signer=self._signer,
            unmatched=self._unmatched,
        )
        if unresolved is not None:
            return checkpoint, await self._paused(walk, unresolved, checkpoint)
        await self._fill_page(walk, form, plan, checkpoint)
        return await self._advance(walk, form, checkpoint), None

    # -- filling -----------------------------------------------------------

    async def _fill_page(
        self,
        walk: _Walk,
        form: ApplicationForm,
        plan: ApplicationPlan,
        checkpoint: ExecutionCheckpoint,
    ) -> None:
        """Fill one page: deterministic values, attachments, then generated text.

        The order is the review order. Values that came from the CV or the
        profile are typed first, so a run that stops half-way has the checkable
        values on the page; model-written text follows, because it is the part
        a reviewer has to read hardest.
        """
        await self._capture(walk, checkpoint)
        by_id = {control.field_id: control for control in form.fields}
        already = len(walk.state.fields_filled)
        for planned in _deterministic_fields(plan):
            await self._fill_one(walk, planned, by_id)
        for planned in _generated_fields(plan):
            await self._fill_one(walk, planned, by_id)
        await self._save(
            replace(
                checkpoint,
                phase=ExecutionPhase.FILLED,
                filled_field_ids=tuple(walk.state.fields_filled[already:]),
                field_journal=(
                    *checkpoint.field_journal,
                    *[
                        {
                            "field_id": field.field_id,
                            "step": form.step_index,
                            "label": field.label,
                            "kind": field.kind.value,
                            "origin": field.origin.value,
                            "evidence_ids": list(field.evidence_ids),
                            "filled": field.field_id in walk.state.fields_filled[already:],
                            "resume_id": str(field.resume_id) if field.resume_id else None,
                            "resume_hash": next(
                                (
                                    resume.content_hash
                                    for resume in walk.request.resumes
                                    if resume.id == field.resume_id
                                ),
                                None,
                            ),
                            "screenshots": list(walk.state.screenshots),
                        }
                        for field in plan.fields
                    ],
                ),
            )
        )
        await self._publish(
            walk.state,
            "application.fields_filled",
            snapshot_version=2,
            field_ids=list(walk.state.fields_filled),
        )

    async def _fill_candidate_answers(
        self,
        walk: _Walk,
        form: ApplicationForm,
        plan: ApplicationPlan,
        answered: Mapping[str, str],
    ) -> None:
        """Type the candidate's own answers to the questions they refused to plan.

        The planner routes a question it could not resolve - an employment type
        with no category, a control it does not understand - to `NEEDS_USER` and
        will not invent a value for it. That refusal is right, and it means the
        candidate's answer never appears in the plan, so the engine puts it on the
        page itself: their words, not something the system derived. Asked twice
        (a resume carries the answer), the same field is filled once.
        """
        by_id = {control.field_id: control for control in form.fields}
        for planned in plan.fields:
            if not planned.needs_user or planned.field_id not in answered:
                continue
            if planned.field_id not in by_id or planned.field_id in walk.state.fields_filled:
                continue
            await self._require_browser()
            await walk.session.fill_field(planned.field_id, answered[planned.field_id])
            walk.state.fields_filled.append(planned.field_id)

    async def _fill_one(
        self,
        walk: _Walk,
        planned: PlannedField,
        by_id: Mapping[str, ApplicationField],
    ) -> None:
        """Fill one planned field, by the route its kind demands.

        A control the extractor could not classify is refused,
        because a value the system derived must never be typed
        into a control it cannot read. The one exception is the
        candidate's own answer: they saw this field's label in
        the pause and chose the words, so their answer belongs
        in the control the walk resolved for it.
        """
        control = by_id.get(planned.field_id)
        if control is None:
            raise PermanentError(
                f"the plan names field {planned.field_id!r}, which this page does not have",
                details={"field_id": planned.field_id},
            )
        await self._require_browser()
        if planned.is_attachment:
            await self._attach(walk, planned)
        elif control.kind is FieldKind.UNKNOWN:
            if planned.origin is not FieldOrigin.USER_PROVIDED:
                raise PermanentError(
                    f"field {planned.field_id!r} was never resolved, so it must not be filled",
                    details={"field_id": planned.field_id},
                )
            await walk.adapter.fill_unresolved(walk.driver.page, control, planned.answer)
        else:
            await walk.adapter.fill_field(walk.driver.page, control, planned.answer)
        walk.state.fields_filled.append(planned.field_id)

    async def _attach(self, walk: _Walk, planned: PlannedField) -> None:
        """Attach a stored resume through the session, never a path.

        The adapter refuses FILE fields by design: the engine asks the browser to
        upload the stored object by id, so no filesystem path ever reaches a
        vendor's form.
        """
        resume_id = planned.resume_id
        if resume_id is None:
            raise PermanentError(
                f"field {planned.field_id!r} asks for a document but no resume was selected",
                details={"field_id": planned.field_id},
            )
        await walk.session.upload_resume(resume_id=resume_id)
        walk.state.attachments.append(resume_id)

    async def _advance(
        self, walk: _Walk, form: ApplicationForm, checkpoint: ExecutionCheckpoint
    ) -> ExecutionCheckpoint:
        """Move to the next step, or stop at the review page.

        A page that offers a submit control is the review page, so the walk stops
        there - and no branch below this point clicks anything a vendor would
        read as a submission.
        """
        walk.state.steps_filled.append(checkpoint.step_index)
        if not _is_review_page(form):
            await self._require_browser()
        if _is_review_page(form) or not await walk.adapter.navigate_next(walk.driver.page):
            await self._capture(walk, checkpoint, label="review")
            return await self._save(
                replace(checkpoint, phase=ExecutionPhase.AT_REVIEW, url=walk.url)
            )
        next_step = checkpoint.advanced(
            step_index=checkpoint.step_index + 1,
            url=walk.url,
            phase=ExecutionPhase.NAVIGATED,
        )
        await self._save(next_step)
        return next_step

    # -- pausing -----------------------------------------------------------

    async def _interrupt(
        self, walk: _Walk, form: ApplicationForm, checkpoint: ExecutionCheckpoint
    ) -> Pause | None:
        """The pause this page forces, or None to keep going."""
        reason = await walk.adapter.detect_auth_requirement(walk.driver.page)
        return detect_page_interrupt(
            reason=reason,
            signals=walk.request.signals,
            form=form,
            context=self._context(walk, checkpoint.step_index),
            ids=self._ids,
            signer=self._signer,
        )

    async def _try_mailbox_verification(
        self, walk: _Walk, pause: Pause, checkpoint: ExecutionCheckpoint
    ) -> ExecutionCheckpoint | None:
        """Answer a verification wall from the mailbox, or None to pause.

        Only `AUTOPILOT` runs may use the mailbox, only when one is wired,
        and only for the two walls email can answer. Everything the mailbox
        says is treated as untrusted input by the reader; here the further
        rule is that a missing or ambiguous answer is a pause, never a
        guess. What the run used lands in the audit log - the code itself,
        never the mail around it.
        """
        if self._mailbox is None or walk.request.mode is not OperationMode.AUTOPILOT:
            return None
        if pause.reason is InterruptReason.OTP_REQUIRED and pause.otp is not None:
            return await self._answer_otp_from_mailbox(walk, pause, checkpoint)
        if pause.reason is InterruptReason.EMAIL_VERIFICATION_REQUIRED:
            return await self._follow_verification_link(walk, checkpoint)
        return None

    async def _answer_otp_from_mailbox(
        self, walk: _Walk, pause: Pause, checkpoint: ExecutionCheckpoint
    ) -> ExecutionCheckpoint | None:
        """Type the mailbox's code into the wall and submit it, or pause."""
        assert pause.otp is not None
        code = await self._poll_for_code(walk, checkpoint)
        if code is None:
            return None
        await self._require_browser()
        await walk.session.fill_field(pause.otp.field_id, code)
        await self._require_browser()
        if not await walk.adapter.navigate_next(walk.driver.page):
            return None
        await self._audit_mailbox_use(walk, "verification_code_used", {"code": code})
        return checkpoint.advanced(
            step_index=checkpoint.step_index + 1,
            url=walk.url,
            phase=ExecutionPhase.NAVIGATED,
        )

    async def _follow_verification_link(
        self, walk: _Walk, checkpoint: ExecutionCheckpoint
    ) -> ExecutionCheckpoint | None:
        """Open the one unambiguous on-domain link, or pause."""
        assert self._mailbox is not None
        links = await self._mailbox.fetch_links(
            sender_domain=_sender_domain_of(walk), not_before=checkpoint.occurred_at
        )
        if len(links) != 1:
            return None
        await self._require_browser()
        await walk.session.navigate(links[0])
        await self._audit_mailbox_use(walk, "verification_link_followed", {"url": links[0]})
        return checkpoint.advanced(
            step_index=checkpoint.step_index + 1,
            url=walk.url,
            phase=ExecutionPhase.NAVIGATED,
        )

    async def _poll_for_code(self, walk: _Walk, checkpoint: ExecutionCheckpoint) -> str | None:
        """The mailbox's one unambiguous code, polled briefly for the mail to land."""
        assert self._mailbox is not None
        import asyncio

        sender_domain = _sender_domain_of(walk)
        deadline = self._clock.now().timestamp() + self._mailbox_poll_seconds
        while True:
            found = await self._mailbox.fetch_code(
                sender_domain=sender_domain, not_before=checkpoint.occurred_at
            )
            if found is not None:
                return found.code
            if self._clock.now().timestamp() >= deadline:
                return None
            await asyncio.sleep(self._mailbox_poll_interval)

    async def _audit_mailbox_use(self, walk: _Walk, event: str, detail: dict[str, object]) -> None:
        """The receipt for the mailbox answer the run just acted on."""
        if self._autopilot_log is None:
            return
        await self._autopilot_log.record(
            candidate_id=walk.request.candidate_id,
            application_id=walk.request.application_id,
            job_id=walk.request.job_id,
            event=event,
            dry_run=walk.request.dry_run,
            at=self._clock.now(),
            detail=detail,
        )

    async def _paused(
        self, walk: _Walk, pause: Pause, checkpoint: ExecutionCheckpoint
    ) -> FillOutcome:
        """Record the pause as the run's position, publish it, and report it."""
        paused_at = replace(
            checkpoint,
            phase=ExecutionPhase.PAUSED,
            url=pause.url or checkpoint.url,
            intervention_reason=pause.reason.value,
        )
        await self._save(paused_at)
        await self._publish(
            walk.state,
            APPLICATION_INTERRUPTED,
            reason=pause.reason.value,
            kind=pause.kind.value,
            step_index=paused_at.step_index,
        )
        if pause.questions:
            await self._publish(
                walk.state,
                APPLICATION_NEEDS_INPUT,
                step_index=paused_at.step_index,
                questions=[question.label for question in pause.questions],
            )
        return self._outcome(walk, paused_at, pause=pause)

    # -- positioning and resuming -----------------------------------------

    async def _position(
        self, walk: _Walk, run: StartedRun | None, pause: Pause | None
    ) -> ExecutionCheckpoint:
        """Where this run begins: the checkpoint's page, or the application.

        A resumed run navigates to the checkpoint's URL *only* when the browser
        is somewhere else. That one condition is what makes a resume a return
        rather than a restart: a pause on step 2 must not send the candidate back
        to step 1, and a page the browser is still sitting on must not cost a
        reload at all.
        """
        carried = _carried_checkpoint(run, pause)
        if carried is not None:
            if walk.url != carried.url:
                await self._require_browser()
                await walk.session.navigate(carried.url)
            return carried
        await self._require_browser()
        await walk.session.navigate(walk.request.url)
        return await self._save(self._checkpoint(walk, step_index=0, phase=ExecutionPhase.OPENED))

    async def _deliver_resume_input(
        self,
        walk: _Walk,
        checkpoint: ExecutionCheckpoint,
        pause: Pause | None,
    ) -> ExecutionCheckpoint:
        """Verify the resume token, then hand the candidate's input to the page.

        Returns the checkpoint the walk continues from: an answered one-time code
        advances a step, because the wall it guarded is behind us and the form it
        guarded is a step of its own.
        """
        if pause is None:
            return checkpoint
        supplied = walk.request.resume
        if supplied is None or supplied.token != pause.resume_token:
            raise PermanentError(
                "resuming an application requires the token of the pause being resumed",
                details={
                    "application_id": str(walk.request.application_id),
                    "step_index": pause.step_index,
                    "reason": pause.reason.value,
                },
            )
        pause.token.verify(self._signer)
        await self._publish(
            walk.state,
            APPLICATION_RESUMED,
            reason=pause.reason.value,
            kind=pause.kind.value,
            step_index=pause.step_index,
        )
        return await self._answer_the_pause(walk, checkpoint, pause, supplied)

    async def _answer_the_pause(
        self,
        walk: _Walk,
        checkpoint: ExecutionCheckpoint,
        pause: Pause,
        supplied: ResumeInput,
    ) -> ExecutionCheckpoint:
        """Deliver what the candidate supplied to the page the run paused on."""
        if pause.kind is PauseKind.ACCOUNT_CREATION_REQUIRED:
            await self._require_account_gone(walk, pause)
            # The wall was a step of its own, and the form behind it is the next
            # one, exactly as with an answered code.
            return checkpoint.advanced(
                step_index=checkpoint.step_index + 1,
                url=walk.url,
                phase=ExecutionPhase.NAVIGATED,
            )
        if pause.reason is InterruptReason.OTP_REQUIRED:
            return await self._answer_otp(walk, checkpoint, pause, supplied)
        if pause.reason is InterruptReason.LOGIN_REQUIRED:
            await self._answer_login(walk, checkpoint, supplied)
        return checkpoint

    async def _answer_otp(
        self,
        walk: _Walk,
        checkpoint: ExecutionCheckpoint,
        pause: Pause,
        supplied: ResumeInput,
    ) -> ExecutionCheckpoint:
        """Type the candidate's one-time code into the wall that demanded it.

        The code is never logged and never put in an event; only the control it
        went into is recorded. A rejected code leaves the vendor on its
        verification page, and that is a pause again - never a retry with a
        guess.
        """
        challenge = pause.otp
        if challenge is None:
            raise PermanentError(
                "the pause claims a one-time code but carries no challenge",
                details={"step_index": pause.step_index},
            )
        code = supplied.answer_for(challenge.field_id)
        if code is None:
            raise NeedsUserActionError(
                f"the verification code for {challenge.field_id!r} is missing",
                prompt=pause.prompt,
                details={"field_id": challenge.field_id, "step_index": pause.step_index},
            )
        await self._require_browser()
        form = await walk.adapter.extract_form(walk.driver.page, step_index=checkpoint.step_index)
        if not _has_field(form, challenge.field_id):
            raise NeedsUserActionError(
                "the page in front of the browser is no longer the verification page",
                prompt="Return to the verification page, then resume.",
                details={"field_id": challenge.field_id, "url": walk.url},
            )
        await self._require_browser()
        await walk.session.fill_field(challenge.field_id, code)
        await self._require_browser()
        if not await walk.adapter.navigate_next(walk.driver.page):
            raise NeedsUserActionError(
                "the verification page offers no control that submits the code",
                prompt=pause.prompt,
                details={"field_id": challenge.field_id},
            )
        after = await walk.adapter.extract_form(
            walk.driver.page, step_index=checkpoint.step_index + 1
        )
        if _has_field(after, challenge.field_id):
            raise NeedsUserActionError(
                "the site rejected the verification code",
                prompt="Check the code the site sent, then resume again.",
                details={"field_id": challenge.field_id, "step_index": checkpoint.step_index},
            )
        return checkpoint.advanced(
            step_index=checkpoint.step_index + 1,
            url=walk.url,
            phase=ExecutionPhase.NAVIGATED,
        )

    async def _answer_login(
        self, walk: _Walk, checkpoint: ExecutionCheckpoint, supplied: ResumeInput
    ) -> None:
        """Sign in with a stored credential, when one was supplied.

        A CAPTCHA or an MFA behind the login is not a credential problem and is
        never treated as one: those stay pauses until the candidate clears them by
        hand. The credential itself never leaves the store - what is published is
        the username and the controls it reached.
        """
        if self._credentials is None or supplied.credential_ref is None:
            return
        await self._require_browser()
        form = await walk.adapter.extract_form(walk.driver.page, step_index=checkpoint.step_index)
        fill = await fill_stored_credential(
            walk.session,
            form=form,
            store=self._credentials,
            candidate_id=walk.request.candidate_id,
            host=checkpoint.host,
            username=supplied.credential_ref,
        )
        await self._publish(
            walk.state,
            APPLICATION_RESUMED,
            reason=InterruptReason.LOGIN_REQUIRED.value,
            credential=fill.to_payload(),
        )

    async def _require_account_gone(self, walk: _Walk, pause: Pause) -> None:
        """An account resume only continues once the wall has fallen.

        The candidate says they created the account; the page decides whether
        they did. Taking the claim as sufficient would walk the run into a login
        form it cannot fill and report progress that never happened.
        """
        still_walled = await walk.adapter.detect_auth_requirement(walk.driver.page)
        if still_walled is not None:
            raise NeedsUserActionError(
                "the account has not been created yet",
                prompt=pause.prompt,
                details={"reason": still_walled.value, "step_index": pause.step_index},
            )

    # -- planning, checkpoints, events -------------------------------------

    async def _plan(self, request: ExecutionRequest, form: ApplicationForm) -> ApplicationPlan:
        """Plan one step, with the candidate's own answers folded in.

        Generation and truthfulness validation happen inside the planner (Plan
        07), which is why the engine cannot fill a generated answer the
        validator refused: such a field arrives here as `NEEDS_USER` and is
        either paused on or left empty.
        """
        if request.mode in BROWSER_MODES:
            await self._require_browser()
        return await self._planner.plan(
            request.job,
            form,
            resumes=request.resumes,
            mode=request.mode,
            signals=request.signals,
            application_id=request.application_id,
            user_answers=_merged_answers(request),
        )

    async def _plan_or_empty(
        self, request: ExecutionRequest, form: ApplicationForm, pause: Pause | None
    ) -> ApplicationPlan:
        """The plan of a page the run cannot fill yet.

        A login wall and an OTP page are not application questions, so planning
        them would spend an answer-engine call per control and then discard the
        result. The empty plan names what stopped the run instead.
        """
        if pause is None:
            return await self._plan(request, form)
        return ApplicationPlan(
            job_id=request.job_id,
            mode=request.mode,
            application_id=request.application_id,
            warnings=(f"the run paused before this page could be planned: {pause.reason.value}",),
            listing_content_hash=stable_hash(request.job.description),
        )

    def _checkpoint(
        self, walk: _Walk, *, step_index: int, phase: ExecutionPhase
    ) -> ExecutionCheckpoint:
        return ExecutionCheckpoint(
            application_id=walk.request.application_id,
            session_id=walk.request.session_id,
            step_index=step_index,
            url=walk.url,
            phase=phase,
            ats_name=walk.adapter.name,
            occurred_at=self._clock.now(),
        )

    async def _save(self, checkpoint: ExecutionCheckpoint) -> ExecutionCheckpoint:
        """Record a position. Called after every phase of every step."""
        await self._checkpoints.save(checkpoint)
        return checkpoint

    def _context(self, walk: _Walk, step_index: int) -> InterruptContext:
        return InterruptContext(
            application_id=walk.request.application_id,
            candidate_id=walk.request.candidate_id,
            job_id=walk.request.job_id,
            session_id=walk.request.session_id,
            step_index=step_index,
            url=walk.url,
            ats_name=walk.adapter.name,
            clock=self._clock,
        )

    async def _advance_planning(self, state: _RunState) -> None:
        """Apply every planning event the current status still allows.

        Written as a filter rather than a branch, so a run that starts at
        `PREPARING` - a resume, or a start that already planned - applies nothing
        instead of raising on an illegal event.
        """
        for event in PLANNING_EVENTS:
            if can_transition(state.status, event):
                await self._transition(state, event)

    async def _transition(self, state: _RunState, event: ApplicationEvent) -> ApplicationStatus:
        """The only place a status changes.

        `next_status` decides what the status becomes, the injected machine
        persists it, and the two results are compared: a machine built on a
        different table fails loudly here rather than letting an application rest
        in a status the table forbids.
        """
        target = next_status(state.status, event)
        applied = await self._machine.transition(state.application_id, Event(event.value))
        if applied != target:
            raise PermanentError(
                "the state machine disagrees with the transition table",
                details={
                    "application_id": str(state.application_id),
                    "event": event.value,
                    "from": state.status.value,
                    "table_says": target.value,
                    "machine_said": applied.value,
                },
            )
        previous = state.status
        state.status = applied
        await self._publish(
            state,
            APPLICATION_STATUS_CHANGED,
            event=event.value,
            previous=previous.value,
            current=applied.value,
            mode=state.mode.value,
        )
        return applied

    async def _publish(self, state: _RunState, name: str, **payload: Any) -> None:
        """Publish one domain event.

        Payloads carry ids, counts, reasons and provenance. Never an answer,
        never a code, never a secret: an event is written to an audit trail and
        streamed to the UI, so anything here is readable by both.
        """
        event = DomainEvent(
            name=name,
            occurred_at=self._clock.now(),
            candidate_id=state.candidate_id,
            payload=dict(payload),
            trace_id=state.trace_id,
            application_id=state.application_id,
            job_id=state.job_id,
        )
        state.events.append(event)
        await self._events.publish(event)

    async def _capture(
        self, walk: _Walk, checkpoint: ExecutionCheckpoint, *, label: str | None = None
    ) -> None:
        """Screenshot a page, so a filled form can be checked afterwards.

        Captured before a page is filled and again at review: the first shows the
        form as the vendor wrote it, the second what the system sent.
        """
        walk.state.screenshots.append(
            await walk.session.capture_state(label=label or f"step-{checkpoint.step_index}")
        )

    def _outcome(
        self, walk: _Walk, checkpoint: ExecutionCheckpoint, *, pause: Pause | None = None
    ) -> FillOutcome:
        state = walk.state
        return FillOutcome(
            application_id=walk.request.application_id,
            candidate_id=walk.request.candidate_id,
            job_id=walk.request.job_id,
            status=state.status,
            mode=walk.request.mode,
            plan=_merge_plans(state.plans, walk.request),
            checkpoint=checkpoint,
            steps_filled=tuple(state.steps_filled),
            fields_filled=tuple(state.fields_filled),
            attachments=tuple(state.attachments),
            screenshots=tuple(state.screenshots),
            events=tuple(state.events),
            pause=pause,
            dry_run=walk.request.dry_run,
        )

    def _adapter_for(self, url: str) -> ATSAdapter:
        adapter = self._ats.ats_for(url)
        if adapter is None:
            raise PermanentError(
                "no ATS adapter claims this URL, so its form cannot be read",
                details={"url": url},
            )
        return adapter


# ---------------------------------------------------------------------------
# Use cases
# ---------------------------------------------------------------------------


class StartApplicationUseCase:
    """Begin an application: plan it, and open it only where the mode allows.

    `PREPARE_ONLY` stops at a reviewable plan. The browsing modes open the
    application, detect what the page demands *before* touching a control, and
    hand back a live session positioned on its first step - or the pause that
    stopped them.
    """

    def __init__(self, engine: _ExecutionEngine) -> None:
        self._engine = engine

    async def execute(self, request: ExecutionRequest) -> StartOutcome:
        """Plan the application, opening a browser only where the mode allows."""
        return await self._engine.start(request)


class FillApplicationUseCase:
    """Fill a started application and stop at the review page.

    Takes the `StartedRun` from `StartApplicationUseCase`, which is what makes
    a pause resumable: a run that stopped on an OTP or an account wall is
    continued by handing the same run back with the candidate's input, and the
    engine picks up from the checkpoint instead of reopening the form.
    """

    def __init__(self, engine: _ExecutionEngine) -> None:
        self._engine = engine

    async def execute(
        self,
        request: ExecutionRequest,
        *,
        run: StartedRun | None = None,
        pause: Pause | None = None,
    ) -> FillOutcome:
        """Fill the form and stop at review, or pause for the candidate.

        `pause` resumes a pause the previous `execute` reported; `run` carries a
        live session forward so a resumed run does not reopen the form.
        """
        return await self._engine.fill(request, run=run, pause=pause)


def build_execution_engine(
    *,
    planner: ApplicationPlanner,
    sessions: BrowserSessionFactory,
    ats: ATSResolver,
    state_machine: ApplicationStateMachine,
    events: EventBus,
    checkpoints: SessionCheckpointStore,
    clock: Clock,
    ids: IdGenerator,
    signer: TokenSigner,
    credentials: CredentialStore | None = None,
    unmatched: UnmatchedQuestionStore | None = None,
    authorize_browser: Callable[[], Awaitable[None]] | None = None,
    mailbox: VerificationMailbox | None = None,
    autopilot_log: AutopilotEventLog | None = None,
    mailbox_poll_seconds: float = 45.0,
    mailbox_poll_interval_seconds: float = 5.0,
) -> _ExecutionEngine:
    """Wire the engine both use cases share.

    A factory rather than two independent constructors, so the composition
    root cannot wire the start and the fill use cases to different
    dependencies - which is how a fill ends up running under a different mode
    gate than the start that planned it.

    `unmatched` is the triage queue, and it is optional for one reason: a
    caller without one still gets every question detected and every pause
    raised, because a run's behaviour must not depend on whether somewhere
    else is keeping a tally.
    """
    return _ExecutionEngine(
        planner=planner,
        sessions=sessions,
        ats=ats,
        state_machine=state_machine,
        events=events,
        checkpoints=checkpoints,
        clock=clock,
        ids=ids,
        signer=signer,
        credentials=credentials,
        unmatched=unmatched,
        authorize_browser=authorize_browser,
        mailbox=mailbox,
        autopilot_log=autopilot_log,
        mailbox_poll_seconds=mailbox_poll_seconds,
        mailbox_poll_interval_seconds=mailbox_poll_interval_seconds,
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _sender_domain_of(walk: _Walk) -> str:
    """The ATS's own domain: the only sender whose mail the run may read."""
    return (urlparse(walk.request.url).hostname or "").lower().rstrip(".")


def _carried_checkpoint(run: StartedRun | None, pause: Pause | None) -> ExecutionCheckpoint | None:
    """Where a carried run or a resume says to continue.

    The pause wins over the run it came from: a run that started on step one
    and stopped on step two continues from step two, which is the whole point
    of carrying a checkpoint instead of a URL.
    """
    if pause is not None:
        return pause.checkpoint
    return None if run is None else run.checkpoint


def _implicit_pause(request: ExecutionRequest, run: StartedRun | None) -> Pause | None:
    """The pause a run is resuming, when the caller did not name one.

    A run that merely *carries* a pause is not a resume: `Start` reports the
    wall it hit, and the fill that follows it must not demand a token for a
    pause nobody is answering. A resume is a resume input asking to continue.
    """
    if run is None or run.pause is None or request.resume is None:
        return None
    return run.pause


def _driver_of(session: BrowserSession) -> BrowserDriver:
    """The session as a driver, or a clear error.

    The capability is checked on the *type*, not the instance: a session
    whose `page` raises until it is launched would fail an `isinstance` or
    `hasattr` check and be rejected for the wrong reason.
    """
    if not hasattr(type(session), "page"):
        raise PermanentError(
            "the browser session does not expose its page, which the ATS adapters need",
            details={"session_type": type(session).__name__},
        )
    return session  # type: ignore[return-value]


def _current_url(driver: BrowserDriver) -> str:
    """Where the browser is now, for the checkpoint.

    Read from the live page rather than remembered, because the browser moves:
    a clicked step, a redirect and a vendor's own navigation all change the URL
    without the engine doing anything.
    """
    url = getattr(driver.page, "url", None)
    return str(url) if url else ""


def _is_review_page(form: ApplicationForm) -> bool:
    """Whether a page is the last one of the flow.

    A page that offers a submit control is a review page in *every* mode. That
    is the structural reason this engine cannot submit: no branch below it
    clicks one.
    """
    return form.submit_label is not None


def _deterministic_fields(plan: ApplicationPlan) -> tuple[PlannedField, ...]:
    """Values the engine types from the CV, the profile or the candidate."""
    return tuple(
        planned
        for planned in plan.fields
        if planned.is_attachment or planned.origin in _DETERMINISTIC_ORIGINS
    )


def _generated_fields(plan: ApplicationPlan) -> tuple[PlannedField, ...]:
    """Model-written values, filled after the checkable ones."""
    return tuple(
        planned
        for planned in plan.fields
        if not planned.is_attachment and planned.origin is _GENERATED_ORIGIN
    )


def _has_field(form: ApplicationForm, field_id: str) -> bool:
    """Whether a page still carries a control."""
    return any(field.field_id == field_id for field in form.fields)


def _candidate_answers(request: ExecutionRequest) -> Mapping[str, str]:
    """The candidate's own answers for this run, resume input included.

    The resume input wins: it is what they typed while the run was paused, which
    is a later and more deliberate act than the answers stored with the plan.
    """
    supplied = request.resume.answers if request.resume is not None else {}
    return {**request.user_answers, **supplied}


def _merged_answers(request: ExecutionRequest) -> Mapping[str, str]:
    """The candidate's answers as the planner sees them."""
    return _candidate_answers(request)


def _plan_without(plan: ApplicationPlan, field_ids: Mapping[str, str]) -> ApplicationPlan:
    """The plan minus the fields the candidate has already answered.

    Used for the interrupt check only: a question the run is about to type must
    not be counted as unanswered, or the resume would pause on the answer it
    was just given.
    """
    if not field_ids:
        return plan
    return replace(plan, fields=tuple(p for p in plan.fields if p.field_id not in field_ids))


def _merge_plans(plans: Sequence[ApplicationPlan], request: ExecutionRequest) -> ApplicationPlan:
    """One plan across every step of a multi-step flow.

    A review screen shows the whole application as a single plan, so the
    per-step plans are merged: every field with its origin, the resume that was
    selected, the worst complexity score any step produced, and the union of
    the warnings.
    """
    return ApplicationPlan(
        job_id=request.job_id,
        fields=tuple(planned for plan in plans for planned in plan.fields),
        resume_id=next((plan.resume_id for plan in plans if plan.resume_id is not None), None),
        application_id=request.application_id,
        mode=request.mode,
        complexity=_worst_complexity(plans),
        warnings=tuple(dict.fromkeys(w for plan in plans for w in plan.warnings)),
        listing_content_hash=stable_hash(request.job.description),
    )


def _worst_complexity(plans: Sequence[ApplicationPlan]) -> ComplexityEstimate | None:
    """The highest complexity score any step produced."""
    estimates = [plan.complexity for plan in plans if plan.complexity is not None]
    if not estimates:
        return None
    return max(estimates, key=lambda estimate: estimate.score)


__all__ = [
    "APPLICATION_INTERRUPTED",
    "APPLICATION_NEEDS_INPUT",
    "APPLICATION_RESUMED",
    "APPLICATION_STATUS_CHANGED",
    "BROWSER_MODES",
    "DRY_RUN_COMPLETED_EVENT",
    "MAX_STEPS",
    "PLANNING_EVENTS",
    "READY_FOR_REVIEW_EVENT",
    "ATSResolver",
    "BrowserDriver",
    "BrowserSessionFactory",
    "ExecutionRequest",
    "FillApplicationUseCase",
    "FillOutcome",
    "SessionCheckpointStore",
    "StartApplicationUseCase",
    "StartOutcome",
    "StartedRun",
    "assert_mode_may_browse",
    "build_execution_engine",
]
