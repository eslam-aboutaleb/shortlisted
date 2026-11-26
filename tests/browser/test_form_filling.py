"""Filling every kind of control a form asks for, and surviving the walls
in front of it (spec §22, §25, §29, §30, §31, §44, §53, §54, §62).

The two committed browser suites each hold one half of this story and neither
holds all of it. `test_application_flow` proves the mode ladder on a form of
text, a number, a select, a textarea and a filename; `test_interrupts` proves
four walls but stops at review; `test_submission` proves the two ends of the
submit and nothing between them. What is missing is the *middle*, and this file
is the middle:

* every control kind a real application form mixes - **radio group, lone
  checkbox, bounded number, real file upload, select, text** - filled through
  the real adapter and then read back **from what the vendor received**;
* the three interrupts, each resumed, each ending in a completed application
  rather than in another pause;
* a validation error the form recovers from, and a submission the vendor
  refuses outright.

Every assertion that matters here is an assertion about the fake ATS's own
record, not about the engine's. `posted = await _received(ats)` reads the
server's `/recorded-events`, so "the value reached the vendor" is observed and
never inferred from the value the test put in a dictionary: a fill that
recorded what it was told and typed nothing would pass a self-referential
assertion and fail this one.

The file the vendor receives is compared **byte for byte** with the file the
harness handed the browser, and the path it was read from is asserted to be
inside this run's scratch directory - because a urlencoded form submits a file
control's *filename* and no bytes at all, which is exactly the kind of upload
that looks right and proves nothing.

Port discipline (a browser suite has already lost a whole day to it): every
fixture here runs on a port the OS assigns to *this* server, read back off the
live listener with `port_of(base_url)` and handed to `browser_settings(..., port=...)`.
There is no fixed port and no probe-then-close helper, because both are a window
in which another process can take the port between choosing it and holding it.
The one non-browser test at the end states that contract as an assertion.
"""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from tests.fake_ats.server import (
    ACCEPTED_APPLICANT_EMAIL,
    BLOCKED_APPLICANT_EMAIL,
    FAKE_OTP,
    serve_fake_ats,
)
from tests.fake_ats.session import (
    FakeATSRegistry,
    InMemoryCheckpointStore,
    PlaywrightBrowserSession,
    RecordingStateMachine,
    SingleSessionFactory,
    browser_settings,
    port_of,
)
from tests.fixtures.submission_policy import allow_fixture_submission

from app.application.answers.generate import AnswerGenerationService
from app.application.answers.validate import TruthfulnessValidator
from app.application.application.complexity import ATSSignals
from app.application.application.execute import (
    ExecutionRequest,
    FillApplicationUseCase,
    FillOutcome,
    StartApplicationUseCase,
    StartedRun,
    build_execution_engine,
)
from app.application.application.interrupts import (
    HmacTokenSigner,
    Pause,
    PauseKind,
    ResumeInput,
)
from app.application.application.planner import ApplicationPlanner
from app.application.application.submit import (
    ApprovalDecision,
    SubmissionOutcome,
    SubmissionRequest,
    SubmitApplicationUseCase,
)
from app.domain.application.state_machine import ApplicationStatus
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
    ApplicationRecord,
    DomainEvent,
    InterruptReason,
    OperationMode,
)
from app.domain.resume.resume import Resume, ResumeKind
from app.domain.resume.selection import GeneralStrategy
from app.infrastructure.application.state_machine import ApplicationStateMachineAdapter
from app.infrastructure.ats.generic import GenericATSAdapter
from app.infrastructure.browser.manager import BrowserManagerFactory
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.repositories.in_memory.application import (
    InMemoryApplicationRepository,
)
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider

pytestmark = pytest.mark.browser

CANDIDATE = CandidateId("candidate-form-filling")
JOB = JobId("job-form-filling")
SESSION = SessionId("session-form-filling")
RESUME_ID = ResumeId("resume-form-filling")
APPLICATION_ID = ApplicationId("application-form-filling")
SIGNING_KEY = b"form-filling-suite-signing-key"
NOW = datetime(2026, 5, 4, 8, 0, tzinfo=UTC)
USERNAME = "eslam@example.com"
PASSWORD = "a password the candidate chose"

APPROVE = ApprovalDecision(approved=True)

#: The cover note is the one value on the field-coverage form the system writes
#: itself, and the one the truthfulness validator has to clear before it is
#: typed: it is model-written prose about the candidate's career, so it is the
#: only answer on the page whose provenance is not the CV or the profile.
GENERATED_ANSWER = "Built Python services for Acme."
SUPPORTED_CLAIM = "built python services"

#: Every answer on the field-coverage form, by field id.
#:
#: Deliberately shaped like the *vendor's* view of the form rather than the
#: engine's: `contact_method` is a radio option's **label** ("Phone"), because
#: that is what the extractor lists and therefore what must be answered,
#: while the vendor receives the option's own `value` ("phone"). A test that
#: asserted the label had been received would be asserting the wrong thing.
FIELD_ANSWERS: dict[str, str] = {
    "full_name": "Eslam Aboutaleb",
    "years_python": "8",
    "employment_type": "full_time",
    "contact_method": "Phone",
    "relocation": "yes",
}

#: The one answer the candidate gives on the form that carries the question no
#: CV can settle. Compared against `FIELD_ANSWERS` rather than reused from it,
#: so a change to one cannot quietly satisfy the other's assertion.
NOTICE_PERIOD_ANSWER = "30 days, as agreed with my manager"

#: The addresses `/invalid/check` refuses and accepts. The refused one is
#: syntactically valid, so the browser lets it through and only the vendor
#: rejects it - which is the failure that fixture exists to reproduce.
INVALID_ANSWERS: dict[str, str] = {
    "applicant_name": "Eslam Aboutaleb",
    "applicant_email": BLOCKED_APPLICANT_EMAIL,
    "notice_days": "30",
}

REFUSED_NOTE = "Available from the first of next month."


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def ats() -> Iterator[str]:
    """The fake ATS, on a port the OS assigns and this test then holds.

    The bind *is* the claim on the port and it lasts until teardown, so there
    is no window in which a concurrent run can take it - which is the bug that
    once broke this whole suite with `Errno 48`.
    """
    with serve_fake_ats() as base_url:
        yield base_url


@pytest.fixture
def resume() -> Resume:
    return Resume(
        id=RESUME_ID,
        candidate_id=CANDIDATE,
        label="Backend Engineer CV",
        kind=ResumeKind.ORIGINAL,
        file_ref="object://resume-form-filling.pdf",
        content_hash="hash-resume-form-filling",
    )


@pytest.fixture
async def browser(ats: str, tmp_path: Path) -> AsyncIterator[PlaywrightBrowserSession]:
    """A real Chromium, pointed at the fake ATS and nothing else.

    The allow-list carries the port this run's fake ATS actually bound, read
    back off the live listener, so the guard stays on and still permits exactly
    the server this test started. The scratch directory is this test's own.
    """
    settings = browser_settings(tmp_path / "profile", port=port_of(ats))
    driver = PlaywrightBrowserSession(
        manager_factory=BrowserManagerFactory(settings=settings),
        settings=settings,
        adapter=GenericATSAdapter(),
        target_host="127.0.0.1",
        session_id=SESSION,
        resume_dir=tmp_path / "scratch",
    )
    try:
        yield driver
    finally:
        await driver.close()


@pytest.fixture
def checkpoints() -> InMemoryCheckpointStore:
    return InMemoryCheckpointStore()


@pytest.fixture
def machine() -> RecordingStateMachine:
    return RecordingStateMachine(start=ApplicationStatus.DISCOVERED)


@pytest.fixture
def bus() -> RecordingEventBus:
    return RecordingEventBus()


@pytest.fixture
def factory(browser: PlaywrightBrowserSession) -> SingleSessionFactory:
    return SingleSessionFactory(browser, adapter=browser.adapter)


@pytest.fixture
def store() -> MemorySession:
    return MemorySession()


@pytest.fixture
def repository(store: MemorySession) -> InMemoryApplicationRepository:
    return InMemoryApplicationRepository(store)


@pytest.fixture
def use_cases(
    *,
    fake_llm: FakeLLMProvider,
    factory: SingleSessionFactory,
    checkpoints: InMemoryCheckpointStore,
    machine: RecordingStateMachine,
    bus: RecordingEventBus,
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
        signer=HmacTokenSigner(SIGNING_KEY),
    )
    return StartApplicationUseCase(engine), FillApplicationUseCase(engine)


# ---------------------------------------------------------------------------
# The vendor's own record
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class VendorRecord:
    """What the fake ATS says it was sent.

    Read from the server rather than assembled by the test, so a value in it
    can only be there because a browser sent it. `requests` is read with an
    exact-equality assertion on its length wherever a test expects one post, so
    an empty list can never satisfy a "the vendor received" claim.
    """

    requests: list[dict[str, Any]]
    accounts: list[dict[str, Any]]
    codes: list[str]

    def to(self, path: str) -> dict[str, Any]:
        """The one post this endpoint received.

        Exact count, never a filter: "the only post" is part of the claim, and
        a `next()` over an empty sequence would quietly hand a test nothing to
        assert on.
        """
        matching = [request for request in self.requests if request["path"] == path]
        assert len(matching) == 1, f"expected one post to {path}, got {matching}"
        return matching[0]

    def paths(self) -> list[str]:
        """Every endpoint that received a post, in order."""
        return [str(request["path"]) for request in self.requests]

    @property
    def is_empty(self) -> bool:
        """Whether the vendor has been sent nothing at all."""
        return not self.requests and not self.accounts and not self.codes


async def _received(base_url: str) -> VendorRecord:
    """Everything the fake ATS actually received."""
    async with httpx.AsyncClient(base_url=base_url) as client:
        payload = (await client.get("/recorded-events")).json()
    return VendorRecord(
        requests=list(payload["requests"]),
        accounts=list(payload["accounts"]),
        codes=list(payload["codes"]),
    )


# ---------------------------------------------------------------------------
# Doubles
# ---------------------------------------------------------------------------


class RecordingEventBus:
    """The event bus, recording the timeline the candidate's UI would show."""

    def __init__(self) -> None:
        self.published: list[DomainEvent] = []

    async def publish(self, event: DomainEvent) -> None:
        self.published.append(event)

    def transitions(self) -> list[str]:
        return [event.payload["event"] for event in self.published]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _job(apply_url: str) -> Job:
    return Job(
        id=JOB,
        source="fake-ats",
        source_job_id="ext-form-filling",
        title="Senior Backend Engineer",
        company="Example Industries",
        company_normalized="example industries",
        description="You will build Python services with FastAPI.",
        requirements=("3+ years of Python",),
        fingerprint="fp-form-filling",
        apply_url=apply_url,
    )


def _knowledge() -> CareerKnowledgeBase:
    """One dated Python role: the CV's whole contribution here.

    Dated and carrying evidence, so the generated cover note can be checked
    against the excerpt rather than merely written.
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
        email=USERNAME,
        phone="+201000000000",
    )
    return CareerKnowledgeBase(candidate_id=CANDIDATE, facts=(fact,), profile=profile)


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


def _script(
    fake_llm: FakeLLMProvider, *, claims: Sequence[str] | None = None
) -> FakeLLMProvider:
    """Script the model that writes the one generated answer on the form.

    The claims are what the truthfulness validator is told the answer asserts;
    anything outside the CV's excerpt turns the generated field into a
    candidate's decision, which is a different test and lives elsewhere.
    """
    fake_llm.when(purpose="answer_generation").returns(
        {"answer": GENERATED_ANSWER, "confidence": 0.8}
    )
    fake_llm.when(purpose="validation").returns(
        {"claims": list(claims) if claims is not None else [SUPPORTED_CLAIM]}
    )
    return fake_llm


def _request(
    mode: OperationMode,
    ats: str,
    *,
    path: str,
    user_answers: Mapping[str, str] | None = None,
    signals: ATSSignals | None = None,
    resumes: Sequence[Resume] = (),
) -> ExecutionRequest:
    """A request for one run against the fake ATS page named by `path`."""
    return ExecutionRequest(
        application_id=APPLICATION_ID,
        candidate_id=CANDIDATE,
        job_id=JOB,
        session_id=SESSION,
        job=_job(f"{ats}{path}"),
        url=f"{ats}{path}",
        mode=mode,
        resumes=tuple(resumes),
        user_answers=dict(user_answers or {}),
        signals=signals,
    )


async def _start_and_fill(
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


def _resume(
    request: ExecutionRequest,
    started: Any,
    pause: Pause,
    **answers: str,
) -> ExecutionRequest:
    """The request that continues `pause`, carrying the candidate's own input."""
    return replace(
        request,
        status=started.status,
        resume=ResumeInput(token=pause.resume_token, answers=dict(answers)),
    )


def _pause_of(outcome: Any) -> Pause:
    """The pause of an outcome, with a type error if there is none."""
    pause = outcome.pause
    assert pause is not None, "this run was expected to pause and did not"
    return pause


async def _reviewed(
    repository: InMemoryApplicationRepository,
    store: MemorySession,
) -> ApplicationRecord:
    """The row the API leaves behind once a run is sitting at review."""
    record = ApplicationRecord(
        id=APPLICATION_ID,
        candidate_id=CANDIDATE,
        job_id=JOB,
        status=ApplicationStatus.READY_FOR_REVIEW,
        mode=OperationMode.REVIEW_AND_SUBMIT,
        idempotency_key="idem-form-filling",
        attempt=1,
        submission_token="submission-token-form-filling",
        created_at=NOW,
        updated_at=NOW,
    )
    await repository.create(record)
    await store.commit()
    return record


async def _submit(
    repository: InMemoryApplicationRepository,
    browser: PlaywrightBrowserSession,
    outcome: FillOutcome,
    job: Job,
    *,
    approval: ApprovalDecision | None = APPROVE,
) -> SubmissionOutcome:
    """Hand the filled review page to the submission controller and click.

    The adapter is the session's own recorder and the driver is the session
    itself, so the control that is clicked is the page that was filled - two
    adapters over one page would make "the vendor got the form" untestable.
    """
    run = StartedRun(
        session=browser,  # type: ignore[arg-type]
        driver=browser,  # type: ignore[arg-type]
        adapter=browser.adapter,  # type: ignore[arg-type]
        checkpoint=outcome.checkpoint,
        form=await browser.extract_form(step_index=outcome.checkpoint.step_index),
        plan=outcome.plan,
    )
    request = SubmissionRequest(
        authorize=allow_fixture_submission,
        application_id=outcome.application_id,
        candidate_id=outcome.candidate_id,
        job_id=outcome.job_id,
        mode=outcome.mode,
        job=job,
        outcome=outcome,
        run=run,
        approval=approval,
        resume_id=outcome.plan.resume_id,
    )
    return await SubmitApplicationUseCase(
        check_policy=allow_fixture_submission,
        repository=repository,
        state_machine=ApplicationStateMachineAdapter(repository),
        events=RecordingEventBus(),
        clock=FrozenClock(NOW),
    ).execute(request)


def _row(store: MemorySession) -> dict[str, Any]:
    """The application's row as committed."""
    return next(
        dict(row)
        for row in store.committed_rows("applications")
        if row["id"] == str(APPLICATION_ID)
    )


async def _create_account_by_hand(browser: PlaywrightBrowserSession) -> None:
    """The candidate creating the account in the browser window.

    Deliberately not the engine: creating an account is creating an identity
    with a password only its owner should choose, so it is the one step in the
    flow the system is not allowed to take, and the test does it the way the
    candidate would.
    """
    await browser.page.locator("#signup_email").fill(USERNAME)
    await browser.page.locator("#signup_password").fill(PASSWORD)
    await browser.page.locator("#signup_password_confirm").fill(PASSWORD)
    await browser.page.locator("#create_account").click()
    # The wall is down: the vendor's post is answered with the form behind it,
    # so what is on screen is that form's own control and no password box.
    assert await browser.page.locator("#full_name").count() == 1
    assert await browser.page.locator("#signup_password").count() == 0


# ---------------------------------------------------------------------------
# The port discipline, stated as an assertion
# ---------------------------------------------------------------------------


async def test_the_allow_list_carries_the_port_this_server_really_bound(
    ats: str, tmp_path: Path
) -> None:
    """The port in the allow-list is the one the live listener answered on.

    Two things could go wrong and both have: a constant used where the bound
    port belonged, and a second server in the same run whose port nobody put in
    an allow-list. So the assertion is on the port the fake ATS really holds -
    read back off its URL, with the server still listening - and on a second
    fake ATS in the same test whose port is demonstrably a different one and is
    demonstrably not in the list.
    """
    port = port_of(ats)
    settings = browser_settings(tmp_path / "profile", port=port)
    assert ats.endswith(f":{port}")
    assert list(settings.allowed_local_ports) == [str(port)]

    async with httpx.AsyncClient(base_url=ats) as client:
        assert (await client.get("/fields")).status_code == 200

    with serve_fake_ats() as other:
        other_port = port_of(other)
        assert other_port != port
        assert str(other_port) not in list(settings.allowed_local_ports)


# ---------------------------------------------------------------------------
# Every control kind, filled and received
# ---------------------------------------------------------------------------


async def test_every_kind_of_control_the_form_asked_for_reaches_the_vendor(
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    browser: PlaywrightBrowserSession,
    ats: str,
    repository: InMemoryApplicationRepository,
    store: MemorySession,
    resume: Resume,
    fake_llm: FakeLLMProvider,
) -> None:
    """The whole form, end to end, checked against what the vendor received.

    Step one is a text control, a bounded number and a select; step two is a
    real multipart upload, a radio group, a lone checkbox and a textarea. Each
    post is compared for **exact equality** with what should have arrived, so a
    control that was skipped, mistyped or given the wrong option's value cannot
    hide behind a subset check.

    The file is compared as bytes against the file the browser was handed, and
    the path it is read from is asserted to be this run's scratch directory: an
    upload is only real if the document itself crossed the wire.
    """
    _script(fake_llm)
    start, fill = use_cases
    await _reviewed(repository, store)
    request = _request(
        OperationMode.REVIEW_AND_SUBMIT,
        ats,
        path="/fields",
        user_answers=FIELD_ANSWERS,
        resumes=(resume,),
    )

    _started, outcome = await _start_and_fill(start, fill, request)

    assert outcome.is_at_review
    assert outcome.steps_filled == (0, 1)
    assert outcome.attachments == (RESUME_ID,)
    assert browser.page.url.endswith("/fields/2")
    # Only the step-one advance has been posted so far: nothing has clicked the
    # vendor's submit control, so no application exists anywhere but here.
    pending = await _received(ats)
    assert pending.paths() == ["/fields/2"]
    assert browser.adapter.submit_calls == 0

    submission = await _submit(repository, browser, outcome, _job(f"{ats}/fields"))

    assert submission.submitted is True
    assert submission.status is ApplicationStatus.SUBMITTED
    record = await _received(ats)
    assert record.paths() == ["/fields/2", "/fields/submit"]

    # Step one: a text control, a bounded number, a select chosen by its value.
    advanced = record.to("/fields/2")
    assert advanced["fields"] == {
        "full_name": "Eslam Aboutaleb",
        "years_python": "8",
        "employment_type": "full_time",
    }

    # Step two: the radio group's option value, the checkbox's own value, and
    # the one generated sentence the truthfulness validator cleared.
    submitted = record.to("/fields/submit")
    assert submitted["fields"] == {
        "contact_method": "phone",
        "relocation": "yes",
        "cover_note": GENERATED_ANSWER,
    }

    assert sorted(submitted["files"]) == ["resume"]
    upload = submitted["files"]["resume"]
    assert upload["filename"] == f"{RESUME_ID}.pdf"
    landed = browser.scratch_dir / upload["filename"]
    assert landed.parent == browser.scratch_dir
    assert landed.is_file()
    assert base64.b64decode(upload["content_b64"]) == landed.read_bytes()
    assert landed.read_bytes().startswith(b"%PDF")

    assert submission.confirmation is not None
    assert submission.confirmation.text == "Application received"
    assert submission.confirmation.url.endswith("/fields/submit")
    assert browser.adapter.submit_calls == 1


async def test_a_radio_group_is_answered_by_its_option_label_not_its_value(
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    browser: PlaywrightBrowserSession,
    ats: str,
    repository: InMemoryApplicationRepository,
    store: MemorySession,
    resume: Resume,
    fake_llm: FakeLLMProvider,
) -> None:
    """A group is one question; the answer names an option and the vendor gets
    that option's own value.

    The plan answers "Phone", because that is the label the extractor listed;
    the vendor receives "phone", because that is the control's `value`. Asserting
    either one alone would miss the whole translation, so both ends are checked:
    the DOM before the click says which control is checked, and the server's
    record says what arrived. The sibling radio's value appearing nowhere is
    asserted too, because a group that sent two answers would be a form the
    employer reads as a contradictory one.
    """
    _script(fake_llm)
    start, fill = use_cases
    await _reviewed(repository, store)
    request = _request(
        OperationMode.REVIEW_AND_SUBMIT,
        ats,
        path="/fields",
        user_answers=FIELD_ANSWERS,
        resumes=(resume,),
    )

    _started, outcome = await _start_and_fill(start, fill, request)

    assert FIELD_ANSWERS["contact_method"] == "Phone", (
        "the plan answers an option label"
    )
    assert await browser.page.locator("#contact_by_email").is_checked() is False
    assert await browser.page.locator("#contact_by_phone").is_checked() is True

    await _submit(repository, browser, outcome, _job(f"{ats}/fields"))

    submitted = (await _received(ats)).to("/fields/submit")
    assert submitted["fields"]["contact_method"] == "phone"
    assert "email" not in submitted["fields"].values()
    assert browser.adapter.submit_calls == 1


async def test_a_bounded_number_and_a_select_are_sent_as_their_own_values(
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    browser: PlaywrightBrowserSession,
    ats: str,
    repository: InMemoryApplicationRepository,
    store: MemorySession,
    resume: Resume,
    fake_llm: FakeLLMProvider,
) -> None:
    """A number arrives as digits and a select as its option's value.

    The number control is `min=0 max=50`, so a value the browser itself would
    refuse cannot be sent: the "8" that arrives is a value the vendor accepted
    against its own constraint, not a string the adapter formatted. The select
    is chosen by value (`full_time`) rather than by its visible text
    ("Full-time"), and the vendor receives the value - which is why an
    application that answered the label would post nothing at all.

    Both live on step one, so they are asserted where the employer reads them:
    the harness's read-back, taken from the DOM while the control was still on
    screen, and then the server's record of what that step posted.
    """
    _script(fake_llm)
    start, fill = use_cases
    await _reviewed(repository, store)
    request = _request(
        OperationMode.REVIEW_AND_SUBMIT,
        ats,
        path="/fields",
        user_answers=FIELD_ANSWERS,
        resumes=(resume,),
    )

    _started, outcome = await _start_and_fill(start, fill, request)

    assert outcome.is_at_review
    read_back = dict(browser.typed)
    assert read_back["years_python"] == "8"
    assert read_back["employment_type"] == "full_time"

    await _submit(repository, browser, outcome, _job(f"{ats}/fields"))

    advanced = (await _received(ats)).to("/fields/2")
    assert advanced["fields"]["years_python"] == "8"
    assert advanced["fields"]["employment_type"] == "full_time"
    assert isinstance(advanced["fields"]["years_python"], str)
    assert advanced["fields"]["years_python"].isdigit()


async def test_only_the_candidate_may_check_a_box_and_the_vendor_knows_which(
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    browser: PlaywrightBrowserSession,
    ats: str,
    repository: InMemoryApplicationRepository,
    store: MemorySession,
    resume: Resume,
    fake_llm: FakeLLMProvider,
) -> None:
    """A checked box is a claim about the candidate, so only they may check it.

    The plan carries the box as the candidate's own answer, which is the only
    provenance the submission checklist accepts for a checkbox, and the vendor
    receives the box's own value. An unchecked box would send nothing at all, so
    the absence of the key is what "unchecked" looks like on the wire - stated
    here as a positive assertion on what did arrive rather than left implied.
    """
    _script(fake_llm)
    start, fill = use_cases
    await _reviewed(repository, store)
    request = _request(
        OperationMode.REVIEW_AND_SUBMIT,
        ats,
        path="/fields",
        user_answers=FIELD_ANSWERS,
        resumes=(resume,),
    )

    _started, outcome = await _start_and_fill(start, fill, request)

    checkbox = outcome.plan.field("relocation")
    assert checkbox is not None
    assert checkbox.kind.value == "CHECKBOX"
    assert await browser.page.locator("#relocation").is_checked() is True

    submission = await _submit(repository, browser, outcome, _job(f"{ats}/fields"))

    assert submission.submitted is True
    submitted = (await _received(ats)).to("/fields/submit")
    assert submitted["fields"]["relocation"] == "yes"


# ---------------------------------------------------------------------------
# The three interrupts
# ---------------------------------------------------------------------------


async def test_a_question_only_the_candidate_can_answer_pauses_and_then_arrives(
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    browser: PlaywrightBrowserSession,
    ats: str,
    resume: Resume,
    fake_llm: FakeLLMProvider,
) -> None:
    """The unanswerable question stops the run, and the candidate's words ship.

    `notice_period` is `data-mystery`: the extractor cannot resolve it, there is
    no CV fact behind it and no profile field, so no answer is produced for it
    and the run pauses naming the question. The candidate answers, the run
    resumes without walking the form again, and the vendor receives *their*
    sentence - read back from the server, and distinguishable from the generated
    cover note on the other form because the wording is asserted to be exactly
    what they typed and is not something this system produced.

    The submit is the candidate's own click: an application carrying a question
    the system could not answer is one the checklist will not let it submit, and
    the human review gate says as much.
    """
    _script(fake_llm)
    start, fill = use_cases
    request = _request(
        OperationMode.REVIEW_AND_SUBMIT,
        ats,
        path="/fields/unknown",
        user_answers={"full_name": "Eslam Aboutaleb"},
        resumes=(resume,),
    )

    started = await start.execute(request)
    assert started.pause is None
    outcome = await fill.execute(
        replace(request, status=started.status), run=started.run
    )

    pause = _pause_of(outcome)
    assert pause.reason is InterruptReason.UNKNOWN_QUESTION
    assert pause.kind is PauseKind.NEEDS_INPUT
    assert [question.field_id for question in pause.questions] == ["notice_period"]
    assert pause.questions[0].label == "Notice period at your current employer"
    # The run stops before it types anything: the page's ordinary control is
    # left alone too, because a step is filled or it is not.
    assert browser.typed == []
    assert (await _received(ats)).is_empty

    outcome = await fill.execute(
        _resume(request, started, pause, notice_period=NOTICE_PERIOD_ANSWER),
        run=started.run,
        pause=pause,
    )

    assert outcome.is_at_review
    assert browser.page.url.endswith("/fields/unknown")
    assert await browser.value_of("notice_period") == NOTICE_PERIOD_ANSWER
    assert await browser.value_of("full_name") == "Eslam Aboutaleb"
    # The system never clicked the vendor's own control.
    assert browser.adapter.submit_calls == 0

    await browser.page.locator("#submit").click()

    submitted = (await _received(ats)).to("/fields/unknown/submit")
    assert submitted["fields"] == {
        "full_name": "Eslam Aboutaleb",
        "notice_period": NOTICE_PERIOD_ANSWER,
    }
    assert NOTICE_PERIOD_ANSWER != GENERATED_ANSWER
    assert await browser.adapter.detect_submission(browser.page) is True


async def test_an_account_the_candidate_must_create_pauses_then_reaches_the_vendor(
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    browser: PlaywrightBrowserSession,
    ats: str,
    repository: InMemoryApplicationRepository,
    store: MemorySession,
    resume: Resume,
    fake_llm: FakeLLMProvider,
) -> None:
    """The system creates no identity; it hands the candidate the controls.

    The pause names the three controls the vendor's page showed and nothing is
    typed into them - a password is the candidate's to choose. Once they have
    created the account, the resume finds the wall genuinely down (the server
    answers `/signup` with the form behind it) and walks the whole application
    to review, where it can be submitted.

    The vendor's record of the account carries the username and no password at
    all, and the assertion says so rather than trusting that it does.
    """
    _script(fake_llm)
    start, fill = use_cases
    await _reviewed(repository, store)
    request = _request(
        OperationMode.REVIEW_AND_SUBMIT,
        ats,
        path="/signup",
        user_answers=FIELD_ANSWERS,
        signals=ATSSignals(requires_account=True),
        resumes=(resume,),
    )

    started = await start.execute(request)

    pause = started.pause
    assert pause is not None
    assert pause.kind is PauseKind.ACCOUNT_CREATION_REQUIRED
    assert pause.reason is InterruptReason.LOGIN_REQUIRED
    assert pause.account_plan is not None
    assert pause.account_plan.username_field_id == "signup_email"
    assert pause.account_plan.password_field_id == "signup_password"
    assert pause.account_plan.confirm_field_id == "signup_password_confirm"
    assert pause.account_plan.is_actionable_by_hand is True
    assert "Create an account" in pause.prompt
    assert browser.typed == []
    assert (await _received(ats)).is_empty

    await _create_account_by_hand(browser)

    outcome = await fill.execute(_resume(request, started, pause), run=started.run)

    assert outcome.is_at_review
    assert browser.page.url.endswith("/fields/2")

    submission = await _submit(repository, browser, outcome, _job(f"{ats}/fields"))

    assert submission.submitted is True
    record = await _received(ats)
    assert record.accounts == [{"username": USERNAME}]
    assert PASSWORD not in json.dumps(record.accounts)
    assert record.paths() == ["/signup/create", "/fields/2", "/fields/submit"]
    assert record.to("/fields/submit")["fields"]["contact_method"] == "phone"


async def test_a_one_time_code_pauses_and_the_vendor_still_gets_the_application(
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    browser: PlaywrightBrowserSession,
    ats: str,
    repository: InMemoryApplicationRepository,
    store: MemorySession,
    resume: Resume,
    fake_llm: FakeLLMProvider,
) -> None:
    """The code goes into the control the pause named, and the run carries on.

    The wall is real: only one code is accepted, so reaching the form behind it
    is evidence the right one was typed rather than evidence that the page
    moved. The vendor's own record of the code it verified is checked as well,
    and so is the completed application behind it - a pause that resolves and
    then stops half-way is not a resume.
    """
    _script(fake_llm)
    start, fill = use_cases
    await _reviewed(repository, store)
    request = _request(
        OperationMode.REVIEW_AND_SUBMIT,
        ats,
        path="/fields/otp",
        user_answers=FIELD_ANSWERS,
        resumes=(resume,),
    )

    started = await start.execute(request)

    pause = started.pause
    assert pause is not None
    assert pause.kind is PauseKind.NEEDS_INPUT
    assert pause.reason is InterruptReason.OTP_REQUIRED
    assert pause.otp is not None
    assert pause.otp.field_id == "otp"
    assert browser.typed == []
    assert (await _received(ats)).is_empty

    outcome = await fill.execute(
        _resume(request, started, pause, otp=FAKE_OTP), run=started.run
    )

    assert outcome.is_at_review
    assert browser.page.url.endswith("/fields/2")

    submission = await _submit(repository, browser, outcome, _job(f"{ats}/fields"))

    assert submission.submitted is True
    record = await _received(ats)
    assert record.codes == [FAKE_OTP]
    assert record.to("/fields/submit")["fields"] == {
        "contact_method": "phone",
        "relocation": "yes",
        "cover_note": GENERATED_ANSWER,
    }


# ---------------------------------------------------------------------------
# A vendor that refuses, and a vendor that will not be clicked
# ---------------------------------------------------------------------------


async def test_a_rejected_value_is_the_vendors_own_error_and_a_correction_is_accepted(
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    browser: PlaywrightBrowserSession,
    ats: str,
    repository: InMemoryApplicationRepository,
    store: MemorySession,
    fake_llm: FakeLLMProvider,
) -> None:
    """Submit bad, get the vendor's refusal, correct it, and be accepted.

    The refusal is the *vendor's*: the server rejects the address, re-renders
    the form and puts its own explanation above it, and the run does not turn
    that into a success. §54 says a page that confirms nothing is uncertain
    rather than submitted, and that is the status the row ends up in - the
    interesting part is what happens next. The form is still on screen, so the
    candidate corrects the one value the vendor named and clicks the vendor's
    own control; the server then records both posts, and the accepted one is
    checked against the refusal it follows.
    """
    _script(fake_llm)
    start, fill = use_cases
    await _reviewed(repository, store)
    request = _request(
        OperationMode.REVIEW_AND_SUBMIT,
        ats,
        path="/invalid/apply",
        user_answers=INVALID_ANSWERS,
    )

    _started, outcome = await _start_and_fill(start, fill, request)

    submission = await _submit(
        repository, browser, outcome, _job(f"{ats}/invalid/apply")
    )

    assert submission.submitted is False
    assert submission.confirmation is None
    assert submission.status is ApplicationStatus.SUBMISSION_UNCERTAIN
    assert _row(store)["status"] == "SUBMISSION_UNCERTAIN"

    rejected = (await _received(ats)).to("/invalid/check")
    assert rejected["fields"] == INVALID_ANSWERS
    error_text = await browser.page.locator("#form-error").inner_text()
    assert error_text.strip() != ""
    assert "could not accept that address" in error_text
    assert await browser.adapter.detect_submission(browser.page) is False
    # The form is still there, so there is something to correct.
    assert await browser.page.locator("#applicant_email").count() == 1
    assert await browser.page.locator("#applicant_email").input_value() == (
        BLOCKED_APPLICANT_EMAIL
    )

    await browser.page.locator("#applicant_email").fill(ACCEPTED_APPLICANT_EMAIL)
    await browser.page.locator("#submit").click()

    record = await _received(ats)
    assert record.paths() == ["/invalid/check", "/invalid/check"]
    accepted = record.requests[1]
    assert accepted["fields"]["applicant_email"] == ACCEPTED_APPLICANT_EMAIL
    assert accepted["fields"]["applicant_name"] == INVALID_ANSWERS["applicant_name"]
    # The form posts to its own action, so the browser is still on
    # `/invalid/check`; the success is in the page, not the URL, and
    # the two assertions below read it the way the adapter does.
    assert browser.page.url.endswith("/invalid/check")
    assert await browser.adapter.detect_submission(browser.page) is True
    assert (
        await browser.adapter.confirmation_text(browser.page) == "Application received"
    )


async def test_a_final_page_with_no_submit_control_fails_with_a_screenshot(
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    browser: PlaywrightBrowserSession,
    ats: str,
    repository: InMemoryApplicationRepository,
    store: MemorySession,
    resume: Resume,
    fake_llm: FakeLLMProvider,
) -> None:
    """A complete application and a page that publishes no way to send it.

    The form is real - the document is attached, the note is typed - and the
    vendor's page simply never rendered a submit control. So the failure is
    found on the page, and what the candidate is left with is a photograph of
    *that* page and its own HTML rather than a bare error string (spec §44).

    The strongest thing this can say is that the vendor received **nothing**:
    there was no control to click, so no POST was made and no application
    exists anywhere but here. Asserting the emptiness is what distinguishes
    "the click failed" from "the click was never possible".
    """
    _script(fake_llm)
    start, fill = use_cases
    await _reviewed(repository, store)
    request = _request(
        OperationMode.REVIEW_AND_SUBMIT,
        ats,
        path="/refused/apply",
        user_answers={"refused_note": REFUSED_NOTE},
        resumes=(resume,),
    )

    _started, outcome = await _start_and_fill(start, fill, request)

    assert outcome.is_at_review
    assert outcome.attachments == (RESUME_ID,)
    assert browser.page.url.endswith("/refused/apply")

    with pytest.raises(PermanentError):
        await _submit(repository, browser, outcome, _job(f"{ats}/refused/apply"))

    row = _row(store)
    assert row["status"] == "FAILED"
    evidence = row["failure_evidence"]
    assert evidence["screenshot"].endswith("failure.png")
    assert "no submit control" in evidence["error"]
    assert "no submit control" in row["error"]
    # The employer's own page, in its own words, not a paraphrase of it.
    assert "One last look" in evidence["dom"]
    assert "hiring team" in evidence["dom"]
    assert browser.adapter.submit_calls == 0
    assert (await _received(ats)).is_empty
