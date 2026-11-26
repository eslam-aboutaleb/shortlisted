"""Unit tests: the triage queue as the execution engine writes it (plan 27).

The emission point is inside the engine - a question that pauses
a run is the same question that enters the queue, written from
one list. These tests drive the real engine with fakes and
assert the consequences, not the mechanism:

* a pause on a question records it, once, with the field's shape
  and category, and the resume that answers it records nothing
  more;
* the same question from a second application is one row, which
  is the whole point of deduplicating by normalized text;
* an engine built without a queue still pauses exactly the same
  way, because no run's behaviour may depend on whether somebody
  elsewhere keeps a tally;
* the one exception to the engine's refusal to fill an unreadable
  control is the candidate's own answer: a `USER_PROVIDED` field
  on an `UNKNOWN` control goes through `fill_unresolved`, and the
  same control on a derived answer is refused instead.
"""

from __future__ import annotations

import base64
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest

from app.application.application.execute import (
    ExecutionCheckpoint,
    ExecutionRequest,
    FillApplicationUseCase,
    StartApplicationUseCase,
    StartedRun,
    build_execution_engine,
)
from app.application.application.interrupts import HmacTokenSigner, ResumeInput
from app.application.application.planner import (
    ApplicationPlan,
    FieldOrigin,
    PlannedField,
)
from app.domain.application.state_machine import ApplicationStatus
from app.domain.application_answer.classification import QuestionCategory
from app.domain.common.clock import FrozenClock, SequentialGenerator
from app.domain.common.errors import PermanentError
from app.domain.common.ids import ApplicationId, CandidateId, JobId, SessionId
from app.domain.job.job import Job
from app.domain.ports import (
    ApplicationField,
    ApplicationForm,
    ApplicationRecord,
    FieldKind,
    OperationMode,
)
from app.infrastructure.application.state_machine import ApplicationStateMachineAdapter
from app.infrastructure.crypto.cipher import AesGcmCipher, EnvMasterKeyProvider
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.repositories.in_memory.application import (
    InMemoryApplicationRepository,
)
from app.infrastructure.db.repositories.in_memory.unmatched import (
    InMemoryUnmatchedQuestionRepository,
)
from app.infrastructure.events.bus import InProcessEventBus

pytestmark = pytest.mark.unit

KEY = bytes(range(32))
KEY_B64 = base64.urlsafe_b64encode(KEY).decode().rstrip("=")

CANDIDATE = CandidateId("engine-triage")
JOB_ID = JobId("77777777-7777-7777-8777-777777777777")
SESSION_ID = SessionId("session-engine-triage")
NOW = datetime(2026, 7, 1, 10, 0, tzinfo=UTC)
APPLY_URL = "https://jobs.example.test/acme/apply"
QUESTION = "What employment type do you need?"


def _cipher() -> AesGcmCipher:
    return AesGcmCipher(EnvMasterKeyProvider(KEY_B64))


def _job() -> Job:
    return Job(
        id=JOB_ID,
        source="ashby",
        source_job_id="ashby-1",
        title="Backend Engineer",
        company="Acme",
        company_normalized="acme",
        description="Build things.",
        apply_url=APPLY_URL,
    )


def _form() -> ApplicationForm:
    """The page as the extractor saw it: an unreadable control, then the rest.

    `employment_type` is a `SELECT` the extractor could not classify, which
    is why it arrives as `UNKNOWN` - the only control whose fill is a
    question of *who* answered rather than what.
    """
    return ApplicationForm(
        fields=(
            ApplicationField(
                field_id="employment_type",
                label="Employment type",
                kind=FieldKind.UNKNOWN,
                required=True,
                input_type="select",
            ),
            ApplicationField(
                field_id="full_name",
                label="Full name",
                kind=FieldKind.TEXT,
                required=True,
                input_type="text",
            ),
        ),
        submit_label="Submit application",
    )


def _unanswered_plan(application_id: ApplicationId) -> ApplicationPlan:
    """The planner's refusal: the question is the candidate's to answer."""
    return ApplicationPlan(
        job_id=JOB_ID,
        application_id=application_id,
        mode=OperationMode.FILL_ONLY,
        fields=(
            PlannedField(
                field_id="employment_type",
                label="Employment type",
                kind=FieldKind.UNKNOWN,
                required=True,
                category=QuestionCategory.OPEN_ENDED,
                answer="",
                origin=FieldOrigin.NEEDS_USER,
                confidence=0.4,
            ),
        ),
    )


def _answered_plan(application_id: ApplicationId) -> ApplicationPlan:
    """The same question, after the candidate answered it: their words."""
    return ApplicationPlan(
        job_id=JOB_ID,
        application_id=application_id,
        mode=OperationMode.FILL_ONLY,
        fields=(
            PlannedField(
                field_id="employment_type",
                label="Employment type",
                kind=FieldKind.UNKNOWN,
                required=True,
                category=QuestionCategory.OPEN_ENDED,
                answer="Full-time",
                origin=FieldOrigin.USER_PROVIDED,
                confidence=1.0,
            ),
        ),
    )


def _drafted_plan(application_id: ApplicationId) -> ApplicationPlan:
    """The question the agent drafted for, and could not answer.

    A draft changes nothing about the pause: the field is still
    required and still unanswered, so the run still stops for the
    candidate. What changes is what the candidate sees when it does -
    the draft, named as a draft, beside the question.
    """
    return ApplicationPlan(
        job_id=JOB_ID,
        application_id=application_id,
        mode=OperationMode.FILL_ONLY,
        fields=(
            PlannedField(
                field_id="motivation",
                label="Why do you want to work at Acme?",
                kind=FieldKind.TEXTAREA,
                required=True,
                category=QuestionCategory.OPEN_ENDED,
                answer="",
                origin=FieldOrigin.NEEDS_USER,
                confidence=0.0,
                draft="This posting emphasises its billing work; [add your own project].",
                note="the agent drafted this because your documents could not answer it",
            ),
        ),
    )


def _derived_plan(application_id: ApplicationId) -> ApplicationPlan:
    """A derived answer for the unreadable control: the refusal's other half."""
    return ApplicationPlan(
        job_id=JOB_ID,
        application_id=application_id,
        mode=OperationMode.FILL_ONLY,
        fields=(
            PlannedField(
                field_id="employment_type",
                label="Employment type",
                kind=FieldKind.UNKNOWN,
                required=True,
                category=QuestionCategory.OPEN_ENDED,
                answer="Full-time",
                origin=FieldOrigin.PROFILE,
                confidence=0.9,
            ),
        ),
    )


class _Page:
    """The page the driver exposes, with a URL the checkpoint reads."""

    url = "https://jobs.example.test/acme/apply"


class _RecordingAdapter:
    """An adapter that records which route each fill took.

    The two lists are the measurement: `fill_field` is the ordinary
    route for a readable control, `fill_unresolved` the exception
    for an unreadable one the candidate answered by name.
    """

    name = "recording"
    host_patterns = ("jobs.example.test",)
    capabilities = frozenset()

    def __init__(self) -> None:
        self.filled: list[tuple[str, str]] = []
        self.unresolved: list[tuple[str, str]] = []

    def can_handle(self, url: str) -> bool:
        return True

    async def detect_auth_requirement(self, page: Any) -> Any:
        return None

    async def detect_captcha(self, page: Any) -> bool:
        return False

    async def extract_form(self, page: Any, *, step_index: int) -> ApplicationForm:
        return _form()

    async def fill_field(self, page: Any, field: ApplicationField, answer: str) -> None:
        self.filled.append((field.field_id, answer))

    async def fill_unresolved(
        self, page: Any, field: ApplicationField, answer: str
    ) -> None:
        self.unresolved.append((field.field_id, answer))

    async def navigate_next(self, page: Any) -> bool:
        return False

    async def submit(self, page: Any) -> bool:
        return False

    async def detect_submission(self, page: Any) -> bool:
        return False


class _FakeSession:
    """The browser session: a page, and nothing that can go wrong."""

    page = _Page()

    def __init__(self) -> None:
        self.navigated: list[str] = []
        self.closed = False
        self.filled: list[tuple[str, str]] = []

    @property
    def session_id(self) -> SessionId:
        return SESSION_ID

    @property
    def is_attached(self) -> bool:
        return True

    async def navigate(self, url: str) -> None:
        self.navigated.append(url)

    async def fill_field(self, field_id: str, value: str) -> None:
        self.filled.append((field_id, value))

    async def capture_state(self, *, label: str) -> str:
        return f"stored/{label}"

    async def close(self) -> None:
        self.closed = True


class _FixedSessionFactory:
    def __init__(self, session: _FakeSession) -> None:
        self._session = session
        self.opened = 0

    async def open(self) -> _FakeSession:
        self.opened += 1
        return self._session


class _FixedResolver:
    def __init__(self, adapter: _RecordingAdapter) -> None:
        self._adapter = adapter

    def ats_for(self, url: str) -> _RecordingAdapter:
        return self._adapter


class _ScriptedPlanner:
    """A planner with one plan per call, in the order the walk asks."""

    def __init__(self, *plans: ApplicationPlan) -> None:
        self._plans = list(plans)
        self.calls = 0

    async def plan(
        self,
        job: Job,
        form: ApplicationForm,
        *,
        resumes: Any = (),
        mode: Any = None,
        signals: Any = None,
        application_id: Any = None,
        user_answers: Any = None,
    ) -> ApplicationPlan:
        index = min(self.calls, len(self._plans) - 1)
        self.calls += 1
        return self._plans[index]


class _MemoryCheckpoints:
    """The checkpoint store, in memory: save and load, nothing else."""

    def __init__(self) -> None:
        self.saved: list[ExecutionCheckpoint] = []

    async def save(self, checkpoint: ExecutionCheckpoint) -> None:
        self.saved.append(checkpoint)

    async def load(
        self, *, application_id: Any, session_id: Any
    ) -> ExecutionCheckpoint | None:
        return self.saved[-1] if self.saved else None


@dataclass
class _Harness:
    """One engine over fakes, plus the row it drives and the two recorders."""

    fill_use_case: FillApplicationUseCase
    start_use_case: StartApplicationUseCase
    applications: InMemoryApplicationRepository
    session: MemorySession
    adapter: _RecordingAdapter
    browser: _FakeSession
    factory: _FixedSessionFactory

    async def request(
        self,
        application_id: ApplicationId,
        *,
        status: ApplicationStatus = ApplicationStatus.DISCOVERED,
        resume: ResumeInput | None = None,
    ) -> ExecutionRequest:
        """A fill request against this harness's application row."""
        return ExecutionRequest(
            application_id=application_id,
            candidate_id=CANDIDATE,
            job_id=JOB_ID,
            session_id=SESSION_ID,
            job=_job(),
            url=APPLY_URL,
            mode=OperationMode.FILL_ONLY,
            status=status,
            resume=resume,
        )

    async def execute(
        self,
        request: ExecutionRequest,
        *,
        run: StartedRun | None = None,
        pause: Any = None,
    ) -> Any:
        """Fill once, seeding the row on the first call.

        The engine drives the state machine, and the machine reads the
        application's current status from the store, so the row has to
        exist and be committed before a fill may touch it.
        """
        await self._seed(request)
        return await self.fill_use_case.execute(request, run=run, pause=pause)

    async def start(self, request: ExecutionRequest) -> Any:
        """Open the run once, seeding the row before anything drives it."""
        await self._seed(request)
        return await self.start_use_case.execute(request)

    async def _seed(self, request: ExecutionRequest) -> None:
        if await self.applications.get_by_id(request.application_id) is not None:
            return
        await self.applications.create(
            ApplicationRecord(
                id=request.application_id,
                candidate_id=CANDIDATE,
                job_id=request.job_id,
                status=ApplicationStatus.DISCOVERED,
                mode=request.mode,
                idempotency_key=str(request.application_id),
                attempt=1,
                submission_token="",
                created_at=NOW,
                updated_at=NOW,
            )
        )
        await self.session.commit()


def _engine(
    *,
    plans: tuple[ApplicationPlan, ...],
    store: InMemoryUnmatchedQuestionRepository | None = None,
    authorize_browser: Callable[[], Awaitable[None]] | None = None,
) -> _Harness:
    """The engine, its browser fakes and the row it runs against."""
    adapter = _RecordingAdapter()
    browser = _FakeSession()
    session = MemorySession()
    applications = InMemoryApplicationRepository(session)
    factory = _FixedSessionFactory(browser)
    engine = build_execution_engine(
        planner=_ScriptedPlanner(*plans),
        sessions=factory,  # type: ignore[arg-type]
        ats=_FixedResolver(adapter),  # type: ignore[arg-type]
        state_machine=ApplicationStateMachineAdapter(applications),
        events=InProcessEventBus(),
        checkpoints=_MemoryCheckpoints(),
        clock=FrozenClock(NOW),
        ids=SequentialGenerator("engine"),
        signer=HmacTokenSigner(b"engine-triage-signing-key"),
        unmatched=store,
        authorize_browser=authorize_browser,
    )
    return _Harness(
        fill_use_case=FillApplicationUseCase(engine),
        start_use_case=StartApplicationUseCase(engine),
        applications=applications,
        session=session,
        adapter=adapter,
        browser=browser,
        factory=factory,
    )


# ---------------------------------------------------------------------------
# The pause writes the queue
# ---------------------------------------------------------------------------


async def test_a_paused_question_enters_the_queue_once() -> None:
    """The pause and the queue entry are written from the same list."""
    store = InMemoryUnmatchedQuestionRepository(cipher=_cipher())
    application_id = ApplicationId("aaaaaaaa-0000-0000-0000-000000000001")
    harness = _engine(plans=(_unanswered_plan(application_id),), store=store)

    outcome = await harness.execute(await harness.request(application_id))

    assert outcome.pause is not None
    assert outcome.pause.questions[0].label == "Employment type"
    pending = await store.list_pending(CANDIDATE)
    assert len(pending) == 1
    entry = pending[0]
    assert entry.question_text == "Employment type"
    assert entry.field_type is FieldKind.UNKNOWN
    assert entry.category is QuestionCategory.OPEN_ENDED
    assert entry.application_id == application_id
    assert entry.banked_at is None


async def test_resuming_the_pause_records_nothing_more() -> None:
    """The answered question is not a second lesson.

    The resume answers the question, so the second walk's detector
    sees the field already answered and queues nothing - and the
    candidate's own answer reaches the unreadable control through
    `fill_unresolved`, which is the exception this fragment exists
    for.
    """
    store = InMemoryUnmatchedQuestionRepository(cipher=_cipher())
    application_id = ApplicationId("aaaaaaaa-0000-0000-0000-000000000002")
    # Three plan calls: the start's, the paused fill's, and the resumed
    # fill's - where the candidate's answer has reached the planner.
    plans = (
        _unanswered_plan(application_id),
        _unanswered_plan(application_id),
        _answered_plan(application_id),
    )
    harness = _engine(plans=plans, store=store)
    started = await harness.start(await harness.request(application_id))
    assert started.run is not None
    assert started.pause is None

    # Every request carries the status the engine actually reached, exactly
    # as the router does: the request re-asserts it from the record, and a
    # stale one would disagree with the state machine.
    paused = await harness.execute(
        await harness.request(application_id, status=started.status), run=started.run
    )
    assert paused.pause is not None
    assert len(await store.list_pending(CANDIDATE)) == 1

    resume_request = await harness.request(
        application_id,
        status=paused.status,
        resume=ResumeInput(
            token=paused.pause.resume_token, answers={"employment_type": "Full-time"}
        ),
    )
    resumed = await harness.execute(resume_request, run=started.run, pause=paused.pause)

    assert resumed.pause is None
    assert resumed.is_at_review is True
    # The candidate's words went in through the unresolved route, typed
    # once, and the ordinary route was never used for this control.
    assert harness.adapter.unresolved == [("employment_type", "Full-time")]
    assert harness.adapter.filled == []
    # One queue entry, recorded by the pause and by nothing since.
    assert len(await store.list_pending(CANDIDATE)) == 1


async def test_two_applications_asking_the_same_question_is_one_entry() -> None:
    """The dedupe, at the point a run writes through it.

    The second application's wording is the same question in a
    different spelling; the row that survives is the first one's,
    so the queue says where a question was first seen.
    """
    store = InMemoryUnmatchedQuestionRepository(cipher=_cipher())
    first_application = ApplicationId("aaaaaaaa-0000-0000-0000-000000000003")
    second_application = ApplicationId("bbbbbbbb-0000-0000-0000-000000000003")

    first_plan = _unanswered_plan(first_application)
    second_plan = ApplicationPlan(
        job_id=first_plan.job_id,
        application_id=second_application,
        mode=first_plan.mode,
        fields=(
            PlannedField(
                field_id="employment_type",
                label="  employment   TYPE ",
                kind=FieldKind.UNKNOWN,
                required=True,
                category=QuestionCategory.OPEN_ENDED,
                answer="",
                origin=FieldOrigin.NEEDS_USER,
                confidence=0.4,
            ),
        ),
    )

    first = _engine(plans=(first_plan,), store=store)
    second = _engine(plans=(second_plan,), store=store)
    await first.execute(await first.request(first_application))
    await second.execute(await second.request(second_application))

    pending = await store.list_pending(CANDIDATE)
    assert len(pending) == 1
    assert pending[0].application_id == first_application
    assert pending[0].question_text == "Employment type"


async def test_an_engine_without_a_queue_still_pauses() -> None:
    """A run's behaviour does not depend on somebody keeping a tally."""
    application_id = ApplicationId("aaaaaaaa-0000-0000-0000-000000000004")
    harness = _engine(plans=(_unanswered_plan(application_id),), store=None)

    outcome = await harness.execute(await harness.request(application_id))

    assert outcome.pause is not None
    assert outcome.pause.reason.value == "UNKNOWN_QUESTION"


async def test_a_drafted_question_pauses_exactly_as_an_unanswered_one() -> None:
    """A draft is a proposal, so the run still stops for the candidate.

    The draft does not clear the field - it cannot, by construction - so
    the pause is taken exactly as before. What the draft adds is what the
    candidate reads when they get there: the question, and the agent's
    own text named as a draft rather than as an answer.
    """
    application_id = ApplicationId("aaaaaaaa-0000-0000-0000-000000000006")
    harness = _engine(plans=(_drafted_plan(application_id),), store=None)

    outcome = await harness.execute(await harness.request(application_id))

    assert outcome.pause is not None
    question = outcome.pause.questions[0]
    assert question.label == "Why do you want to work at Acme?"
    assert (
        question.draft
        == "This posting emphasises its billing work; [add your own project]."
    )
    prompt = outcome.pause.prompt
    assert "Why do you want to work at Acme?" in prompt
    # The draft is named as a draft, or a candidate skimming the prompt
    # would send text the system never claimed was theirs.
    assert "the agent drafted" in prompt
    assert "[add your own project]" in prompt


# ---------------------------------------------------------------------------
# The refusal's other half
# ---------------------------------------------------------------------------


async def test_a_derived_answer_for_the_unreadable_control_is_refused() -> None:
    """The one exception is the candidate: everything else is refused.

    A `PROFILE` answer on an `UNKNOWN` control is a value the system
    derived for a control it cannot read, so the engine refuses it and
    never reaches either fill route - which is what keeps a guess out
    of a vendor's form.
    """
    application_id = ApplicationId("aaaaaaaa-0000-0000-0000-000000000005")
    harness = _engine(plans=(_derived_plan(application_id),), store=None)

    with pytest.raises(PermanentError) as exc:
        await harness.execute(await harness.request(application_id))

    assert "never resolved" in str(exc.value)
    assert harness.adapter.unresolved == []
    assert harness.adapter.filled == []
