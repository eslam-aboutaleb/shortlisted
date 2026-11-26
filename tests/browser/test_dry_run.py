"""A dry run against a real vendor page (plan 30, spec §43).

Every assertion here is one a double cannot make. The dry run's claim is
that the form is filled, the review page is screenshotted, and the vendor's
submit control is never clicked - so all three are checked on a real
Chromium, over the real generic adapter, against the fake ATS's own pages:

* the run stops at the review page with `DRY_RUN_COMPLETED`, a status
  nothing can submit from;
* the vendor received **nothing**: the adapter recorded no click and the
  fake ATS's own `/recorded-submissions` holds no form, so this is not an
  engine-internal claim but the vendor's own account of what reached it;
* the form is still filled and still waiting - the candidate can read the
  review page in the very browser the dry run left it in, and ask for the
  real run afterwards.

The last test runs the same form *without* the flag, which is what makes
these assertions discriminate: the only difference between the two runs is
the flag.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest
from tests.fake_ats.server import port_of, serve_fake_ats
from tests.fake_ats.session import (
    FakeATSRegistry,
    InMemoryCheckpointStore,
    PlaywrightBrowserSession,
    RecordingStateMachine,
    SingleSessionFactory,
    browser_settings,
)

from app.application.answers.generate import AnswerGenerationService
from app.application.answers.validate import TruthfulnessValidator
from app.application.application.execute import (
    ExecutionRequest,
    FillApplicationUseCase,
    StartApplicationUseCase,
    build_execution_engine,
)
from app.application.application.interrupts import ExecutionPhase, HmacTokenSigner
from app.application.application.planner import ApplicationPlanner
from app.domain.application.state_machine import ApplicationEvent, ApplicationStatus
from app.domain.candidate.career import (
    CandidateProfile,
    CareerFact,
    CareerKnowledgeBase,
    EvidenceKind,
    EvidenceSpan,
    FactCategory,
)
from app.domain.common.ids import (
    ApplicationId,
    CandidateId,
    FactId,
    JobId,
    ResumeId,
    SessionId,
)
from app.domain.job.job import Job
from app.domain.ports import Event, OperationMode
from app.domain.resume.resume import Resume, ResumeKind
from app.domain.resume.selection import GeneralStrategy
from app.infrastructure.ats.generic import GenericATSAdapter
from app.infrastructure.browser.manager import BrowserManagerFactory
from app.infrastructure.events.bus import InProcessEventBus

pytestmark = pytest.mark.browser

CANDIDATE = CandidateId("candidate-dry-run")
APPLICATION = ApplicationId("application-dry-run")
JOB = JobId("job-dry-run")
SESSION = SessionId("session-dry-run")

#: The second run of the discrimination test: a distinct application id, so it
#: cannot inherit the first one's status or its walk.
REAL_RUN = ApplicationId("application-real-run")

#: The two fields only the candidate can answer. Supplying them is what lets
#: the run reach the review page instead of pausing on a question.
CANDIDATE_ANSWERS = {
    "employment_type": "full_time",
    "referral": "A colleague at Acme referred me.",
}

GENERATED_ANSWER = "Built Python services for Acme."
SUPPORTED_CLAIM = "built python services"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_ats() -> Iterator[str]:
    """The local fake ATS, on a port the OS picks and this run then holds."""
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

    The egress guard's loopback allowance is widened to exactly the port the
    fake ATS bound, so a dry run still cannot reach a real vendor's site.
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
    fake_llm: Any,
    factory: SingleSessionFactory,
    checkpoints: InMemoryCheckpointStore,
    machine: RecordingStateMachine,
    bus: InProcessEventBus,
    frozen_clock: Any,
    id_generator: Any,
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


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _knowledge() -> CareerKnowledgeBase:
    """One dated Python role, which is the CV's whole contribution here.

    It is dated and it carries evidence, so the numeric question has a
    defensible answer and a generated sentence can be checked against the
    excerpt. The same knowledge base the engine suite plans from, so the only
    difference between this file's runs and that one's is the flag under test.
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


def _planner(fake_llm: Any) -> ApplicationPlanner:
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


def _script(fake_llm: Any) -> None:
    """The one generated answer and the one claim that supports it."""
    fake_llm.when(purpose="answer_generation").returns(
        {"answer": GENERATED_ANSWER, "confidence": 0.8}
    )
    fake_llm.when(purpose="validation").returns({"claims": [SUPPORTED_CLAIM]})


def _request(
    fake_ats: str,
    resume: Resume,
    *,
    dry_run: bool,
    application_id: ApplicationId = APPLICATION,
    path: str = "/",
) -> ExecutionRequest:
    """A request for one run on the fake ATS, with `dry_run` as asked for."""
    return ExecutionRequest(
        application_id=application_id,
        candidate_id=CANDIDATE,
        job_id=JOB,
        session_id=SESSION,
        job=Job(
            id=JOB,
            source="fake-ats",
            source_job_id="ext-dry-run",
            title="Senior Backend Engineer",
            company="Example Industries",
            company_normalized="example industries",
            description="You will build Python services with FastAPI.",
            requirements=("3+ years of Python",),
            fingerprint="fp-dry-run",
            apply_url=f"{fake_ats}{path}",
        ),
        url=f"{fake_ats}{path}",
        mode=OperationMode.REVIEW_AND_SUBMIT,
        resumes=(resume,),
        user_answers=dict(CANDIDATE_ANSWERS),
        dry_run=dry_run,
    )


async def _received(base_url: str) -> list[dict[str, Any]]:
    """Every form the vendor was actually sent, newest last."""
    async with httpx.AsyncClient(base_url=base_url) as client:
        response = await client.get("/recorded-submissions")
    return list(response.json())


async def _fill(
    start: StartApplicationUseCase,
    fill: FillApplicationUseCase,
    request: ExecutionRequest,
) -> tuple[Any, Any]:
    """Start a run, then fill it with the status re-asserted from the store."""
    started = await start.execute(request)
    outcome = await fill.execute(
        replace(request, status=started.status), run=started.run
    )
    return started, outcome


# ---------------------------------------------------------------------------
# The dry run itself
# ---------------------------------------------------------------------------


async def test_a_dry_run_stops_at_the_review_page_in_a_status_nothing_submits(
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    resume: Resume,
    fake_llm: Any,
    fake_ats: str,
    machine: RecordingStateMachine,
) -> None:
    """The form is filled from step one to step two, and the run stops there.

    `DRY_RUN_COMPLETED` is the engine's own answer to this request, and it is
    not `READY_FOR_REVIEW` - the status every submit guard reads.
    """
    _script(fake_llm)
    start, fill = use_cases

    _started, outcome = await _fill(
        start, fill, _request(fake_ats, resume, dry_run=True)
    )

    assert outcome.status is ApplicationStatus.DRY_RUN_COMPLETED
    assert outcome.dry_run is True
    assert outcome.can_submit is False
    assert outcome.is_at_review is False
    assert outcome.checkpoint.phase is ExecutionPhase.AT_REVIEW
    assert outcome.steps_filled == (0, 1)
    # The events the machine was asked for are the lifecycle's, ending in the
    # dry-run stop - and never either of the two that lead to a click.
    assert machine.applied[-1] == ApplicationEvent.DRY_RUN_COMPLETED.value
    assert ApplicationEvent.USER_APPROVED.value not in machine.applied
    assert ApplicationEvent.START_SUBMITTING.value not in machine.applied


async def test_a_dry_run_never_clicks_the_vendors_submit_control(
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    resume: Resume,
    browser_session: PlaywrightBrowserSession,
    fake_llm: Any,
    fake_ats: str,
) -> None:
    """No click, and no form at the vendor either.

    Two observations of one fact: the adapter's own click counter, and the
    fake ATS's record of every submission it was sent. The second cannot be
    satisfied by an engine-internal bookkeeping error.
    """
    _script(fake_llm)
    start, fill = use_cases

    _started, _outcome = await _fill(
        start, fill, _request(fake_ats, resume, dry_run=True)
    )

    assert browser_session.adapter.submit_calls == 0
    assert await _received(fake_ats) == []
    # The browser is still on the form the run filled, its submit control
    # unclicked and the filled values still readable out of the DOM.
    assert browser_session.page.url.endswith("/step/2")
    assert await browser_session.page.locator("#submit").count() == 1
    assert (
        await browser_session.value_of("employment_type")
        == CANDIDATE_ANSWERS["employment_type"]
    )


async def test_a_dry_run_captures_the_pre_submit_state_as_an_artifact(
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    resume: Resume,
    browser_session: PlaywrightBrowserSession,
    fake_llm: Any,
    fake_ats: str,
) -> None:
    """The review screenshot is what the candidate will actually read.

    Without the artifact the dry run would prove only that nothing happened;
    the screenshot is the evidence of what *would* have been sent.
    """
    _script(fake_llm)
    start, fill = use_cases

    _started, outcome = await _fill(
        start, fill, _request(fake_ats, resume, dry_run=True)
    )

    assert browser_session.screenshots == [
        "object://screenshots/step-0.png",
        "object://screenshots/step-1.png",
        "object://screenshots/review.png",
    ]
    assert outcome.screenshots == tuple(browser_session.screenshots)


async def test_the_same_form_without_the_flag_reaches_review_as_it_always_did(
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    resume: Resume,
    browser_session: PlaywrightBrowserSession,
    fake_llm: Any,
    fake_ats: str,
) -> None:
    """The discriminating test: one flag, two different stops.

    The ordinary run fills the same form the same way and stops at review,
    where a submit may be issued. Everything else - the answers, the steps,
    the screenshots - is identical, which is what makes "a dry run never
    submits" a statement about the flag rather than about a weaker run.
    """
    _script(fake_llm)
    start, fill = use_cases

    _dry_started, dry_outcome = await _fill(
        start, fill, _request(fake_ats, resume, dry_run=True)
    )
    _real_started, real_outcome = await _fill(
        start, fill, _request(fake_ats, resume, dry_run=False, application_id=REAL_RUN)
    )

    assert dry_outcome.steps_filled == real_outcome.steps_filled == (0, 1)
    assert dry_outcome.screenshots == real_outcome.screenshots
    assert dry_outcome.status is ApplicationStatus.DRY_RUN_COMPLETED
    assert dry_outcome.can_submit is False
    # The ordinary run reaches review - and still does not click: the engine
    # has no submit path in any mode, dry run or not.
    assert real_outcome.status is ApplicationStatus.READY_FOR_REVIEW
    assert real_outcome.can_submit is True
    assert real_outcome.dry_run is False
    assert browser_session.adapter.submit_calls == 0
    assert await _received(fake_ats) == []


async def test_the_way_out_of_a_dry_run_is_a_retry_that_runs_it_for_real(
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    resume: Resume,
    browser_session: PlaywrightBrowserSession,
    fake_llm: Any,
    fake_ats: str,
    machine: RecordingStateMachine,
) -> None:
    """A dry run is a stop, not a dead end.

    The candidate asks for the real run with the retry edge, and the second
    walk starts the lifecycle from the top: the form is filled again, review
    is reached again, and the vendor's record is still empty.
    """
    _script(fake_llm)
    start, fill = use_cases
    _started, dry_outcome = await _fill(
        start, fill, _request(fake_ats, resume, dry_run=True)
    )
    assert dry_outcome.status is ApplicationStatus.DRY_RUN_COMPLETED

    applied = await machine.transition(APPLICATION, Event(ApplicationEvent.RETRY.value))
    assert applied is ApplicationStatus.DISCOVERED

    _again_started, real_outcome = await _fill(
        start, fill, _request(fake_ats, resume, dry_run=False)
    )

    assert real_outcome.status is ApplicationStatus.READY_FOR_REVIEW
    assert real_outcome.can_submit is True
    assert real_outcome.steps_filled == (0, 1)
    assert browser_session.adapter.submit_calls == 0
    assert await _received(fake_ats) == []
