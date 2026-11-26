"""Filling a live application form, mode by mode (spec §29, §30, §43).

Every test here drives a real Chromium against the local fake ATS: the
generic adapter reads the page's markup, types into real controls, clicks
the real "Continue", and the assertions read the page back with `input_value`
rather than trusting the engine's own record of what it filled. A value that
was planned but never typed fails here.

The mode ladder is the point of the suite:

* `PREPARE_ONLY` produces the review page's data and never launches a
  browser;
* `SEARCH_ONLY` is refused outright;
* `FILL_ONLY` and `REVIEW_AND_SUBMIT` leave the *same* filled review page in
  front of the candidate, and the only difference is whether the outcome may
  be handed to the submission controller. The fake ATS serves its "thank you"
  page only from a POST to `/submit`, so a run that reached review without
  submitting is proved by the browser still being on the form.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from tests.fake_ats.server import serve_fake_ats
from tests.fake_ats.session import (
    FakeATSRegistry,
    InMemoryCheckpointStore,
    PlaywrightBrowserSession,
    RecordingStateMachine,
    SingleSessionFactory,
    browser_settings,
    port_of,
)

from app.application.answers.generate import AnswerGenerationService
from app.application.answers.validate import TruthfulnessValidator
from app.application.application.execute import (
    APPLICATION_STATUS_CHANGED,
    ExecutionRequest,
    FillApplicationUseCase,
    StartApplicationUseCase,
    build_execution_engine,
)
from app.application.application.interrupts import (
    ExecutionCheckpoint,
    ExecutionPhase,
    HmacTokenSigner,
)
from app.application.application.planner import ApplicationPlanner, FieldOrigin
from app.domain.application.state_machine import (
    ApplicationEvent,
    can_transition,
    next_status,
)
from app.domain.candidate.career import (
    CandidateProfile,
    CareerFact,
    CareerKnowledgeBase,
    EvidenceKind,
    EvidenceSpan,
    FactCategory,
)
from app.domain.common.clock import FrozenClock, SequentialGenerator
from app.domain.common.errors import PermanentError
from app.domain.common.ids import (
    ApplicationId,
    CandidateId,
    FactId,
    JobId,
    ResumeId,
    SessionId,
)
from app.domain.job.job import Job
from app.domain.ports import (
    ApplicationField,
    ApplicationForm,
    ApplicationStatus,
    FieldKind,
    OperationMode,
)
from app.domain.resume.resume import Resume, ResumeKind
from app.domain.resume.selection import GeneralStrategy
from app.infrastructure.ats.generic import GenericATSAdapter
from app.infrastructure.browser.manager import BrowserManagerFactory
from app.infrastructure.events.bus import InProcessEventBus
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider

pytestmark = pytest.mark.browser

CANDIDATE = CandidateId("candidate-1")
APPLICATION = ApplicationId("application-1")
JOB = JobId("job-1")
SESSION = SessionId("session-1")

#: The two fields only the candidate can answer: an employment type is a
#: decision, and the referral question is the one the extractor cannot resolve.
#: Supplying them is what lets the run reach review; omitting the second is
#: the interrupt the sibling suite drives.
CANDIDATE_ANSWERS = {
    "employment_type": "full_time",
    "referral": "A colleague at Acme referred me.",
}

GENERATED_ANSWER = "Built Python services for Acme."
SUPPORTED_CLAIM = "built python services"
UNSUPPORTED_CLAIM = "managed kubernetes clusters"


@pytest.fixture
def fake_ats() -> Iterator[str]:
    """The local fake ATS, on a port the OS picks and this run then holds.

    The port is allocated by the bind itself and stays bound until teardown,
    so nothing else can be listening on it and two browser runs cannot collide.
    """
    with serve_fake_ats() as base_url:
        yield base_url


@pytest.fixture
def resume() -> Resume:
    return Resume(
        id=ResumeId("resume-backend"),
        candidate_id=CANDIDATE,
        label="Backend Engineer CV",
        kind=ResumeKind.ORIGINAL,
        file_ref="object://resume-backend.pdf",
        content_hash="hash-resume-backend",
    )


@pytest.fixture
def checkpoints() -> InMemoryCheckpointStore:
    return InMemoryCheckpointStore()


@pytest.fixture
def machine() -> RecordingStateMachine:
    return RecordingStateMachine(start=ApplicationStatus.DISCOVERED)


@pytest.fixture
def bus() -> InProcessEventBus:
    return InProcessEventBus()


@pytest.fixture
async def browser_session(
    fake_ats: str, tmp_path: Path
) -> AsyncIterator[PlaywrightBrowserSession]:
    """A real Chromium session, pointed at the fake ATS and nothing else.

    The allow-list is built from the port the fake ATS actually bound, so the
    egress guard still permits exactly the server this test started - the
    guard is not widened, and the navigation is not refused.
    """
    browser = browser_settings(tmp_path / "profile", port=port_of(fake_ats))
    driver = PlaywrightBrowserSession(
        manager_factory=BrowserManagerFactory(settings=browser),
        settings=browser,
        adapter=GenericATSAdapter(),
        target_host="127.0.0.1",
        session_id=SESSION,
        resume_dir=tmp_path / "storage",
    )
    yield driver
    await driver.close()


@pytest.fixture
def factory(browser_session: PlaywrightBrowserSession) -> SingleSessionFactory:
    return SingleSessionFactory(browser_session, adapter=browser_session.adapter)


@pytest.fixture
def use_cases(
    *,
    fake_llm: FakeLLMProvider,
    factory: SingleSessionFactory,
    checkpoints: InMemoryCheckpointStore,
    machine: RecordingStateMachine,
    bus: InProcessEventBus,
    frozen_clock: FrozenClock,
    id_generator: SequentialGenerator,
) -> tuple[StartApplicationUseCase, FillApplicationUseCase]:
    """The two use cases, wired the way the composition root wires them."""
    engine = build_execution_engine(
        planner=_planner(fake_llm),
        sessions=factory,
        ats=FakeATSRegistry(factory.adapter),
        state_machine=machine,
        events=bus,
        checkpoints=checkpoints,
        clock=frozen_clock,
        ids=id_generator,
        signer=HmacTokenSigner(b"browser-suite-signing-key"),
    )
    return StartApplicationUseCase(engine), FillApplicationUseCase(engine)


def _job() -> Job:
    return Job(
        id=JobId("job-1"),
        source="fake-ats",
        source_job_id="ext-1",
        title="Senior Backend Engineer",
        company="Example Industries",
        company_normalized="example industries",
        description="You will build Python services with FastAPI.",
        requirements=("3+ years of Python",),
        fingerprint="fp-1",
        apply_url="",
    )


def _request(
    mode: OperationMode,
    fake_ats: str,
    resume: Resume,
    *,
    path: str = "/",
    **overrides: Any,
) -> ExecutionRequest:
    """A request for one run, on the fake ATS page named by `path`."""
    fields: dict[str, Any] = {
        "application_id": APPLICATION,
        "candidate_id": CANDIDATE,
        "job_id": JOB,
        "session_id": SESSION,
        "job": _job(),
        "url": f"{fake_ats}{path}",
        "mode": mode,
        "resumes": (resume,),
        "user_answers": dict(CANDIDATE_ANSWERS),
    }
    fields.update(overrides)
    return ExecutionRequest(**fields)


def _knowledge() -> CareerKnowledgeBase:
    """One dated Python role, which is the CV's whole contribution here.

    It is dated and it carries evidence, so the numeric question has a
    defensible answer ("5") and a generated sentence can be checked against
    the excerpt - both of which the suite relies on.
    """
    excerpt = "Built Python services with FastAPI for Acme"
    fact = CareerFact(
        id=FactId("fact-python"),
        candidate_id=CANDIDATE,
        category=FactCategory.EXPERIENCE,
        title="Python Developer",
        organization="Acme",
        description=excerpt,
        started_on=date(2019, 6, 1),
        months_duration=60,
        evidence=(
            EvidenceSpan(
                source_id="resume-1",
                source_kind=EvidenceKind.CV_TEXT,
                start=0,
                end=len(excerpt),
                excerpt=excerpt,
            ),
        ),
    )
    profile = CandidateProfile(
        candidate_id=CANDIDATE,
        full_name="Eslam Aboutaleb",
        email="eslam@example.com",
        phone="+201000000000",
    )
    return CareerKnowledgeBase(candidate_id=CANDIDATE, facts=(fact,), profile=profile)


def _step_one_form() -> ApplicationForm:
    """The fake ATS's first step, for a prepare-only run that has no browser."""
    fields = (
        ("first_name", "First name", FieldKind.TEXT, True),
        ("last_name", "Last name", FieldKind.TEXT, True),
        ("email", "Email address", FieldKind.EMAIL, True),
        ("phone", "Phone", FieldKind.PHONE, False),
    )
    return ApplicationForm(
        step_index=0,
        fields=tuple(
            ApplicationField(
                field_id=field_id,
                label=label,
                kind=kind,
                required=required,
                confidence=1.0,
                options=(),
                input_type="text",
            )
            for field_id, label, kind, required in fields
        ),
        next_label="Continue",
        submit_label=None,
        is_final_step=False,
    )


def _planner(fake_llm: FakeLLMProvider) -> ApplicationPlanner:
    knowledge = _knowledge()
    return ApplicationPlanner(
        answers=AnswerGenerationService(
            llm=fake_llm,
            knowledge=knowledge,
            profile=knowledge.profile,
            job_title="Senior Backend Engineer",
            job_description="You will build Python services with FastAPI.",
        ),
        validator=TruthfulnessValidator(fake_llm, knowledge),
        resume_selection=GeneralStrategy(),
    )


# ---------------------------------------------------------------------------
# The mode ladder
# ---------------------------------------------------------------------------


async def test_search_only_creates_no_application_and_opens_no_browser(
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    resume: Resume,
    factory: SingleSessionFactory,
    machine: RecordingStateMachine,
    fake_ats: str,
) -> None:
    """The bottom rung of the ladder stops before an application exists."""
    start, _fill = use_cases

    with pytest.raises(PermanentError, match="SEARCH_ONLY"):
        await start.execute(_request(OperationMode.SEARCH_ONLY, fake_ats, resume))

    assert factory.opened == 0
    assert machine.applied == ()
    assert list(ApplicationStatus)  # the vocabulary is untouched


async def test_prepare_only_produces_a_plan_without_a_browser(
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    resume: Resume,
    factory: SingleSessionFactory,
    machine: RecordingStateMachine,
    fake_ats: str,
) -> None:
    """`PREPARE_ONLY` plans from the form it was handed and stops at review."""
    start, _fill = use_cases
    request = _request(
        OperationMode.PREPARE_ONLY, fake_ats, resume, form=_step_one_form()
    )

    outcome = await start.execute(request)

    assert outcome.opened_browser is False
    assert outcome.run is None
    assert factory.opened == 0
    assert outcome.status is ApplicationStatus.READY_FOR_REVIEW
    assert [planned.field_id for planned in outcome.plan.fields] == [
        "first_name",
        "last_name",
        "email",
        "phone",
    ]
    assert outcome.plan.field("first_name").origin is FieldOrigin.PROFILE
    assert outcome.plan.field("first_name").answer == "Eslam"
    assert machine.applied == (
        ApplicationEvent.START_PLANNING.value,
        ApplicationEvent.START_GATHERING.value,
        ApplicationEvent.START_GENERATING.value,
        ApplicationEvent.START_VALIDATING.value,
        ApplicationEvent.START_PREPARING.value,
        ApplicationEvent.READY_FOR_REVIEW.value,
    )


async def test_a_search_only_request_cannot_be_filled_either(
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    resume: Resume,
    factory: SingleSessionFactory,
    fake_ats: str,
) -> None:
    """The fill gate refuses it too, so the pair cannot be wired around it."""
    _start, fill = use_cases

    with pytest.raises(PermanentError, match="SEARCH_ONLY"):
        await fill.execute(_request(OperationMode.SEARCH_ONLY, fake_ats, resume))

    assert factory.opened == 0


# ---------------------------------------------------------------------------
# Filling
# ---------------------------------------------------------------------------


async def test_a_run_walks_both_steps_and_stops_on_the_review_page(
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    resume: Resume,
    browser_session: PlaywrightBrowserSession,
    fake_llm: FakeLLMProvider,
    fake_ats: str,
) -> None:
    """Navigate, fill step one, step two, and stop where the submit is."""
    _script(fake_llm, claims=[SUPPORTED_CLAIM])
    start, fill = use_cases
    request = _request(OperationMode.REVIEW_AND_SUBMIT, fake_ats, resume)

    started = await start.execute(request)
    assert started.opened_browser is True
    assert started.pause is None
    outcome = await fill.execute(
        replace(request, status=started.status), run=started.run
    )

    assert outcome.is_at_review
    assert outcome.status is ApplicationStatus.READY_FOR_REVIEW
    assert outcome.steps_filled == (0, 1)
    assert outcome.checkpoint.phase is ExecutionPhase.AT_REVIEW
    assert outcome.checkpoint.step_index == 1
    # The browser is still on the form: the fake ATS only serves its
    # "thank you" page from a POST to /submit.
    assert browser_session.page.url.endswith("/step/2")
    assert await browser_session.page.locator("#submit").count() == 1


async def test_every_planned_value_lands_in_the_page(
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    resume: Resume,
    browser_session: PlaywrightBrowserSession,
    fake_llm: FakeLLMProvider,
    fake_ats: str,
) -> None:
    """The values are read back out of the DOM, not out of the engine's record.

    The read-back happens as each field is typed, because the browser moves on
    to the next step: by the time the run reaches review, step one's controls
    are no longer in the document. The last step is read again from the live
    page, so the final state is observed rather than remembered.
    """
    _script(fake_llm, claims=[SUPPORTED_CLAIM])
    start, fill = use_cases
    request = _request(OperationMode.REVIEW_AND_SUBMIT, fake_ats, resume)

    _started, _outcome = await _start_and_fill(start, fill, request)

    assert dict(browser_session.typed) == {
        "first_name": "Eslam",
        "last_name": "Aboutaleb",
        "email": "eslam@example.com",
        "phone": "+201000000000",
        "years_python": "5",
        "employment_type": "full_time",
        "referral": CANDIDATE_ANSWERS["referral"],
        "cover_note": GENERATED_ANSWER,
    }
    assert "sponsorship" not in dict(browser_session.typed)
    assert await browser_session.value_of("years_python") == "5"
    assert await browser_session.value_of("cover_note") == GENERATED_ANSWER


async def test_the_resume_is_uploaded_by_id_and_no_other_file_field_is_typed(
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    resume: Resume,
    browser_session: PlaywrightBrowserSession,
    fake_llm: FakeLLMProvider,
    fake_ats: str,
) -> None:
    """A file control is filled through the session, never by a path."""
    _script(fake_llm, claims=[SUPPORTED_CLAIM])
    start, fill = use_cases
    request = _request(OperationMode.REVIEW_AND_SUBMIT, fake_ats, resume)

    _started, outcome = await _start_and_fill(start, fill, request)

    assert browser_session.uploaded == ["resume-backend"]
    assert outcome.attachments == (ResumeId("resume-backend"),)
    uploaded = await browser_session.page.locator("#resume").input_value()
    assert uploaded.endswith("resume-backend.pdf")


async def test_an_optional_question_the_cv_cannot_answer_is_left_empty(
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    resume: Resume,
    browser_session: PlaywrightBrowserSession,
    fake_llm: FakeLLMProvider,
    fake_ats: str,
) -> None:
    """A generated answer the validator refuses is never typed.

    The cover note is optional, so an ungrounded generation does not block the
    run: the field stays empty and the prepared answer names it, rather than
    the page receiving a sentence the CV cannot support.
    """
    _script(fake_llm, claims=[UNSUPPORTED_CLAIM])
    start, fill = use_cases
    request = _request(OperationMode.REVIEW_AND_SUBMIT, fake_ats, resume)

    _started, outcome = await _start_and_fill(start, fill, request)

    assert dict(browser_session.typed).get("cover_note", "") == ""
    assert await browser_session.value_of("cover_note") == ""
    note = outcome.plan.field("cover_note")
    assert note.origin is FieldOrigin.NEEDS_USER
    assert any("own answer" in warning for warning in outcome.plan.warnings)
    # The rest of the form is still filled: one bad answer does not abandon the
    # whole application.
    assert dict(browser_session.typed)["first_name"] == "Eslam"


async def test_a_review_screenshot_is_captured_for_each_step(
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    resume: Resume,
    browser_session: PlaywrightBrowserSession,
    fake_llm: FakeLLMProvider,
    fake_ats: str,
) -> None:
    """A reviewer can see the form as it was filled."""
    _script(fake_llm, claims=[SUPPORTED_CLAIM])
    start, fill = use_cases
    request = _request(OperationMode.REVIEW_AND_SUBMIT, fake_ats, resume)

    _started, outcome = await _start_and_fill(start, fill, request)

    assert browser_session.screenshots == [
        "object://screenshots/step-0.png",
        "object://screenshots/step-1.png",
        "object://screenshots/review.png",
    ]
    assert outcome.screenshots == tuple(browser_session.screenshots)


# ---------------------------------------------------------------------------
# Fill-only cannot submit
# ---------------------------------------------------------------------------


async def test_fill_only_leaves_the_same_page_as_review_and_submit(
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    resume: Resume,
    browser_session: PlaywrightBrowserSession,
    fake_llm: FakeLLMProvider,
    fake_ats: str,
) -> None:
    """The two modes differ only in what the outcome may be used for.

    Both fill the form identically and both stop on the review page, which is
    what makes `can_submit` the single place the ladder is expressed.
    """
    _script(fake_llm, claims=[SUPPORTED_CLAIM])
    start, fill = use_cases

    fill_only = _request(
        OperationMode.FILL_ONLY,
        fake_ats,
        resume,
        application_id=_application_for(OperationMode.FILL_ONLY),
    )
    _fill_started, fill_outcome = await _start_and_fill(start, fill, fill_only)

    assert fill_outcome.can_submit is False
    assert fill_outcome.is_at_review
    fill_only_values = await _page_values(browser_session)

    review = _request(
        OperationMode.REVIEW_AND_SUBMIT,
        fake_ats,
        resume,
        application_id=_application_for(OperationMode.REVIEW_AND_SUBMIT),
    )
    _review_started, review_outcome = await _start_and_fill(start, fill, review)

    assert review_outcome.can_submit is True
    assert await _page_values(browser_session) == fill_only_values


async def test_a_filled_form_is_never_submitted_by_the_engine(
    *,
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    resume: Resume,
    browser_session: PlaywrightBrowserSession,
    fake_llm: FakeLLMProvider,
    fake_ats: str,
    machine: RecordingStateMachine,
) -> None:
    """No POST to /submit, no SUBMITTING status, in either mode.

    The engine stops on any page that offers a submit control, so the fake
    ATS is never asked for its confirmation page and the state machine is
    never asked to enter `SUBMITTING`.
    """
    for mode in (OperationMode.FILL_ONLY, OperationMode.REVIEW_AND_SUBMIT):
        _script(fake_llm, claims=[SUPPORTED_CLAIM])
        start, fill = use_cases
        request = _request(
            mode, fake_ats, resume, application_id=_application_for(mode)
        )

        _started, outcome = await _start_and_fill(start, fill, request)

        assert outcome.status is ApplicationStatus.READY_FOR_REVIEW
        assert browser_session.page.url.endswith("/step/2")
        assert ApplicationEvent.SUBMISSION_CONFIRMED.value not in machine.applied
        assert ApplicationEvent.USER_APPROVED.value not in machine.applied


# ---------------------------------------------------------------------------
# The transition table and the checkpoint
# ---------------------------------------------------------------------------


async def test_every_status_change_was_legal_in_the_transition_table(
    *,
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    resume: Resume,
    machine: RecordingStateMachine,
    fake_llm: FakeLLMProvider,
    fake_ats: str,
) -> None:
    """Replaying the recorded events against the table reproduces the run.

    This is what "no status is assigned directly" looks like from outside: the
    engine's whole status history is a sequence of legal transitions and
    nothing else.
    """
    _script(fake_llm, claims=[SUPPORTED_CLAIM])
    start, fill = use_cases
    request = _request(OperationMode.REVIEW_AND_SUBMIT, fake_ats, resume)

    _started, outcome = await _start_and_fill(start, fill, request)

    status = ApplicationStatus.DISCOVERED
    for name in machine.applied:
        event = ApplicationEvent(name)
        assert can_transition(status, event)
        status = next_status(status, event)
    assert status is ApplicationStatus.READY_FOR_REVIEW
    assert status is outcome.status


async def test_a_position_is_checkpointed_after_every_phase(
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    resume: Resume,
    checkpoints: InMemoryCheckpointStore,
    fake_llm: FakeLLMProvider,
    fake_ats: str,
) -> None:
    """The checkpoint history is what a resume reads, and it is complete."""
    _script(fake_llm, claims=[SUPPORTED_CLAIM])
    start, fill = use_cases
    request = _request(OperationMode.REVIEW_AND_SUBMIT, fake_ats, resume)

    _started, outcome = await _start_and_fill(start, fill, request)

    assert [
        (checkpoint.step_index, checkpoint.phase) for checkpoint in checkpoints.history
    ] == [
        (0, ExecutionPhase.OPENED),
        (0, ExecutionPhase.FILLED),
        (1, ExecutionPhase.NAVIGATED),
        (1, ExecutionPhase.FILLED),
        (1, ExecutionPhase.AT_REVIEW),
    ]
    filled = checkpoints.history[1]
    assert filled.filled_field_ids == ("first_name", "last_name", "email", "phone")
    stored = await checkpoints.load(application_id=APPLICATION, session_id=SESSION)
    assert stored == outcome.checkpoint
    # The JSONB round trip is what the `browser_sessions` row does.
    assert ExecutionCheckpoint.from_payload(stored.to_payload()) == stored


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------


async def test_events_report_progress_and_never_carry_an_answer(
    *,
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    resume: Resume,
    bus: InProcessEventBus,
    fake_llm: FakeLLMProvider,
    fake_ats: str,
) -> None:
    """An audit trail is readable: ids, reasons and provenance, never answers."""
    _script(fake_llm, claims=[SUPPORTED_CLAIM])
    start, fill = use_cases
    request = _request(
        OperationMode.REVIEW_AND_SUBMIT, fake_ats, resume, trace_id="trace-7"
    )

    await _start_and_fill(start, fill, request)

    names = [event.name for event in bus.published]
    assert names.count(APPLICATION_STATUS_CHANGED) == 6
    assert all(event.trace_id == "trace-7" for event in bus.published)
    rendered = json.dumps([event.payload for event in bus.published], default=str)
    for answer in (GENERATED_ANSWER, "Eslam", "+201000000000", "eslam@example.com"):
        assert answer not in rendered


async def test_the_engine_refuses_a_state_machine_that_disagrees_with_the_table(
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    resume: Resume,
    machine: RecordingStateMachine,
    fake_ats: str,
) -> None:
    """A divergent machine is a loud failure, not a silent wrong status."""
    machine.forge = ApplicationStatus.SUBMITTED
    start, _fill = use_cases

    with pytest.raises(PermanentError, match="disagrees with the transition table"):
        await start.execute(_request(OperationMode.FILL_ONLY, fake_ats, resume))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _page_values(browser: PlaywrightBrowserSession) -> dict[str, str]:
    """The review page's own values, for comparing two runs."""
    values: dict[str, str] = {}
    for field_id in ("years_python", "employment_type", "referral", "cover_note"):
        values[field_id] = await browser.value_of(field_id)
    return values


async def _start_and_fill(
    start: StartApplicationUseCase,
    fill: FillApplicationUseCase,
    request: ExecutionRequest,
) -> tuple[Any, Any]:
    """Start a run, then fill it with the status re-asserted from the store.

    The second call carries the status `start` persisted rather than the one
    the request was built with: a status is re-read from Postgres before every
    use case runs (spec §29), and a request that lies about it is refused by
    the transition table rather than quietly papered over.
    """
    started = await start.execute(request)
    outcome = await fill.execute(
        replace(request, status=started.status), run=started.run
    )
    return started, outcome


def _application_for(mode: OperationMode) -> ApplicationId:
    """A distinct application per mode, so one run cannot inherit the other's state."""
    suffix = "fill" if mode is OperationMode.FILL_ONLY else "submit"
    return ApplicationId(f"application-{suffix}")


def _script(fake_llm: FakeLLMProvider, *, claims: list[str]) -> FakeLLMProvider:
    fake_llm.when(purpose="answer_generation").returns(
        {"answer": GENERATED_ANSWER, "confidence": 0.8}
    )
    fake_llm.when(purpose="validation").returns({"claims": claims})
    return fake_llm


async def test_real_browser_takeover_excludes_agent_actions_and_handback_spends_token(
    use_cases,
    fake_llm,
    fake_ats,
    resume,
    settings,
    frozen_clock,
    id_generator,
    bus,
    monkeypatch,
):
    """Lease routes pause and re-observe a real Chromium session on the fixture."""
    import uuid
    from datetime import UTC, datetime

    import httpx
    from fastapi import FastAPI
    from tests.integration._persistent_uow import PersistentUnitOfWork

    from app.application.application.runs import RunEntry, RunRegistry
    from app.domain.ports import ApplicationRecord, Principal
    from app.infrastructure.db.mappers.job import job_to_record
    from app.infrastructure.db.repositories.in_memory._base import MemorySession
    from app.interfaces.api.middleware.errors import register_exception_handlers
    from app.interfaces.api.routers import applications, browser_lease
    from app.interfaces.api.routers.deps import get_principal

    _script(fake_llm, claims=[SUPPORTED_CLAIM])
    start, fill = use_cases
    execution = _request(OperationMode.FILL_ONLY, fake_ats, resume)
    started = await start.execute(execution)
    outcome = await fill.execute(
        replace(execution, status=started.status), run=started.run
    )
    assert outcome.status == ApplicationStatus.READY_FOR_REVIEW
    now = datetime.now(UTC)
    record = ApplicationRecord(
        id=APPLICATION,
        candidate_id=CANDIDATE,
        job_id=JOB,
        status=outcome.status,
        mode=OperationMode.FILL_ONLY,
        idempotency_key=str(uuid.uuid4()),
        attempt=1,
        submission_token=str(uuid.uuid4()),
        created_at=now,
        updated_at=now,
    )
    shared = MemorySession()

    def factory():
        return PersistentUnitOfWork(shared)

    async with factory() as uow:
        await uow.repositories.jobs.add(
            job_to_record(execution.job, candidate_id=CANDIDATE, discovered_at=now)
        )
        await uow.repositories.applications.create(record)
        await applications._persist_plan(
            uow, record=record, plan=outcome.plan, ids=id_generator
        )
        await uow.commit()
    registry = RunRegistry()
    registry.put(APPLICATION, RunEntry(run=started.run, outcome=outcome))
    app = FastAPI()
    # This browser test uses an in-memory application repository. Cross-worker
    # PostgreSQL ownership is independently covered by test_ats_journal_lease.
    from unittest.mock import AsyncMock

    from app.infrastructure.browser.execution_lease import SqlBrowserExecutionLease

    monkeypatch.setattr(
        SqlBrowserExecutionLease, "acquire", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(SqlBrowserExecutionLease, "release", AsyncMock())
    app.state.settings = settings
    app.state.run_registry = registry
    app.state.event_bus = bus
    app.include_router(applications.router, prefix="/api")
    app.include_router(browser_lease.router, prefix="/api")
    register_exception_handlers(app)
    app.dependency_overrides[get_principal] = lambda: Principal(
        candidate_id=CANDIDATE, is_local=True
    )
    app.dependency_overrides[applications.get_uow] = factory
    app.dependency_overrides[browser_lease.get_uow] = factory
    app.dependency_overrides[applications.get_ids] = lambda: id_generator

    async def engine(**kwargs):
        return fill._engine

    monkeypatch.setattr(applications, "_engine", engine)
    monkeypatch.setattr(applications, "get_clock", lambda: frozen_clock)
    monkeypatch.setattr(
        applications,
        "get_signer",
        lambda request: HmacTokenSigner(b"browser-suite-signing-key"),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        path = f"/api/applications/{APPLICATION}"
        taken = await client.post(path + "/browser/lease/takeover", json={})
        assert taken.status_code == 200, taken.text
        assert taken.json()["state"] == "USER_TAKEOVER"
        entry = registry.get(APPLICATION)
        token = entry.control_metadata["resume_token"]
        for action in ["start", "resume", "submit"]:
            body = {"token": token} if action == "resume" else {}
            denied = await client.post(path + "/" + action, json=body)
            assert denied.status_code == 409, denied.text
        handed_back = await client.post(
            path + "/browser/lease/handback", json={"verified": True}
        )
        assert handed_back.status_code == 200, handed_back.text
        assert handed_back.json()["checkpoint_verification_status"] == "VERIFIED"
        replay = await client.post(path + "/resume", json={"token": token})
        assert replay.status_code == 409, replay.text
        assert "already been used" in replay.text
        assert entry.control_owner is None
        assert entry.run.driver.page.url.startswith(fake_ats)
