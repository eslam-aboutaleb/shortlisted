"""Submission against a real vendor page (spec §30, §44, §53, §54).

The unit suite for the submission controller runs on hand-written doubles,
which can prove the controller's *decisions* and cannot prove anything about
a page. These tests close that gap: a real Chromium, the real generic ATS
adapter, and the fake ATS's own pages. So what is asserted here is only what a
double cannot assert -

* the review page really is the last page before the vendor's own submit
  control, and the click really lands on the page the vendor answers with;
* the values that were filled really are what the vendor received;
* the confirmation artefacts are read out of the live DOM, not echoed back
  from a stub;
* a vendor whose server failed leaves a photograph of *its own error page* on
  the row (spec §44);
* a vendor that accepts the click and confirms nothing is
  `SUBMISSION_UNCERTAIN`, never an inferred success (spec §54).

Nothing here fakes a vendor's silence by lying about detection. The
uncertain branch is reached by a page that really says nothing recognisable,
because a double that returns `False` from `detect_submission` would prove
only that the controller obeys a boolean.

Every path runs through `SubmitApplicationUseCase` over the real in-memory
repository and the real state machine, so a status asserted here is one the
transition table allowed. The prepared application is hand-built on purpose:
the planner has its own tests, and an application whose every answer came from
the CV would only prove the fixture.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from tests.fake_ats.server import port_of, serve_fake_ats
from tests.fake_ats.session import (
    PlaywrightBrowserSession,
    RecordingATSAdapter,
    browser_settings,
)
from tests.fixtures.submission_policy import allow_fixture_submission

from app.application.application.execute import FillOutcome, StartedRun
from app.application.application.interrupts import ExecutionCheckpoint, ExecutionPhase
from app.application.application.planner import (
    ApplicationPlan,
    FieldOrigin,
    PlannedField,
)
from app.application.application.submit import (
    APPROVED,
    ApprovalDecision,
    SubmissionRequest,
    SubmitApplicationUseCase,
)
from app.domain.application.state_machine import ApplicationStatus
from app.domain.application_answer.classification import QuestionCategory
from app.domain.common.clock import FrozenClock
from app.domain.common.errors import NeedsUserActionError, PermanentError
from app.domain.common.ids import (
    ApplicationId,
    CandidateId,
    JobId,
    ResumeId,
    SessionId,
)
from app.domain.job.job import Job
from app.domain.ports import (
    ApplicationRecord,
    ATSAdapter,
    DomainEvent,
    FieldKind,
    OperationMode,
)
from app.infrastructure.application.state_machine import ApplicationStateMachineAdapter
from app.infrastructure.ats.generic import GenericATSAdapter
from app.infrastructure.browser.manager import BrowserManagerFactory
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.repositories.in_memory.application import (
    InMemoryApplicationRepository,
)

pytestmark = [pytest.mark.browser]

CANDIDATE = CandidateId("candidate-submission")
JOB_ID = JobId("33333333-3333-5333-8333-333333333333")
APPLICATION_ID = ApplicationId("44444444-4444-5444-8444-444444444444")
RESUME_ID = ResumeId("resume-submission")
SESSION_ID = SessionId("session-submission")
SUBMISSION_TOKEN = "submission-token-1"
NOW = datetime(2026, 5, 4, 8, 0, tzinfo=UTC)
EMAIL = "eslam@example.com"

#: What a review page of the fake ATS's two-step form holds once the run has
#: answered it. `referral` is the one control the extractor cannot resolve, so
#: it is a value only a person could have supplied - which makes it the right
#: one to look for in what the vendor received.
STEP_TWO_ANSWERS: tuple[tuple[str, str], ...] = (
    ("years_python", "8"),
    ("employment_type", "full_time"),
    ("referral", "A colleague's referral"),
)

#: The silent vendor's own form, which is urlencoded - so what it received is
#: readable as fields rather than as a multipart envelope.
SILENT_ANSWERS: tuple[tuple[str, str], ...] = (
    ("full_name", "Eslam Aboutaleb"),
    ("email", EMAIL),
)

#: Every member `ATSAdapter` declares. `runtime_checkable` only checks that
#: an attribute exists, so the conformance test walks the list itself and then
#: proves each one delegates.
ATS_ADAPTER_MEMBERS = (
    "name",
    "host_patterns",
    "capabilities",
    "can_handle",
    "detect_application",
    "detect_captcha",
    "detect_auth_requirement",
    "extract_form",
    "fill_field",
    "navigate_next",
    "submit",
    "confirmation_text",
    "detect_submission",
)

#: The adapter members retired in favour of the ones above. A recorder that
#: still answered them would be an adapter the registry could route to and the
#: engine could never submit through.
RETIRED_ADAPTER_MEMBERS = (
    "supports_application_url",
    "detect_application_url",
    "submit_step",
    "matches",
)


# ---------------------------------------------------------------------------
# Doubles
# ---------------------------------------------------------------------------


class DelegatingSpy:
    """A wrapped adapter that records which member the recorder called.

    Not a stub of the port: every member answers, so the recorder is the only
    thing under test. Its job is to make "delegated" an observation - the
    recorder's own `typed` list and `submit_calls` counter cannot show that a
    member reached the adapter underneath rather than answering itself.
    """

    name = "spy"
    host_patterns = ("ats.test",)
    capabilities = frozenset({"fill", "navigate", "submit"})

    def __init__(self) -> None:
        self.called: list[str] = []

    def can_handle(self, url: str) -> bool:
        self.called.append("can_handle")
        return True

    async def detect_application(self, page: Any) -> bool:
        self.called.append("detect_application")
        return True

    async def detect_captcha(self, page: Any) -> bool:
        self.called.append("detect_captcha")
        return False

    async def detect_auth_requirement(self, page: Any) -> Any:
        self.called.append("detect_auth_requirement")
        return None

    async def extract_form(self, page: Any, *, step_index: int) -> Any:
        self.called.append("extract_form")
        return "form"

    async def fill_field(self, page: Any, field: Any, answer: str) -> None:
        self.called.append("fill_field")

    async def navigate_next(self, page: Any) -> bool:
        self.called.append("navigate_next")
        return False

    async def submit(self, page: Any) -> bool:
        self.called.append("submit")
        return True

    async def confirmation_text(self, page: Any) -> str:
        self.called.append("confirmation_text")
        return "spy confirmation"

    async def detect_submission(self, page: Any) -> bool:
        self.called.append("detect_submission")
        return True


@dataclass(slots=True)
class _Driver:
    """`BrowserDriver` over the harness session: its page is the session's."""

    session: PlaywrightBrowserSession

    @property
    def page(self) -> Any:
        return self.session.page

    @property
    def session_id(self) -> SessionId:
        return SESSION_ID

    @property
    def is_attached(self) -> bool:
        return True


class RecordingEventBus:
    """The event bus, recording the timeline the candidate's UI would show."""

    def __init__(self) -> None:
        self.published: list[DomainEvent] = []

    async def publish(self, event: DomainEvent) -> None:
        self.published.append(event)

    def transitions(self) -> list[str]:
        return [event.payload["event"] for event in self.published]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def ats() -> Iterator[str]:
    """The fake ATS: a two-step form, a confirmation page, and two broken ones."""
    with serve_fake_ats() as base_url:
        yield base_url


@pytest.fixture
async def session(ats: str, tmp_path: Path) -> AsyncIterator[PlaywrightBrowserSession]:
    """A real browser session pointed at the fake ATS, closed afterwards.

    The allow-list carries the port the fake ATS actually bound, and the
    profile is this test's own, so a concurrent run of this file cannot find
    its cache directory already in use.
    """
    settings = browser_settings(tmp_path / "profile", port=port_of(ats))
    harness = PlaywrightBrowserSession(
        manager_factory=BrowserManagerFactory(settings=settings),
        settings=settings,
        adapter=GenericATSAdapter(),
        target_host="127.0.0.1",
        session_id=SESSION_ID,
        resume_dir=tmp_path / "artifacts",
    )
    try:
        yield harness
    finally:
        await harness.close()


@pytest.fixture
def store() -> MemorySession:
    """The in-memory session the application rows live in."""
    return MemorySession()


@pytest.fixture
def repository(store: MemorySession) -> InMemoryApplicationRepository:
    """The application store the use case writes to."""
    return InMemoryApplicationRepository(store)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _job(apply_url: str) -> Job:
    return Job(
        id=JOB_ID,
        source="greenhouse",
        source_job_id="gh-77",
        title="Senior Backend Engineer",
        company="Acme",
        company_normalized="acme",
        description="Distributed systems in Python.",
        apply_url=apply_url,
    )


def _field(
    field_id: str,
    label: str,
    answer: str,
    *,
    kind: FieldKind = FieldKind.TEXT,
    category: QuestionCategory = QuestionCategory.PERSONAL,
    origin: FieldOrigin = FieldOrigin.PROFILE,
    required: bool = True,
) -> PlannedField:
    return PlannedField(
        field_id=field_id,
        label=label,
        kind=kind,
        required=required,
        category=category,
        answer=answer,
        origin=origin,
        confidence=0.95,
    )


def _plan(*, warnings: tuple[str, ...] = ()) -> ApplicationPlan:
    return ApplicationPlan(
        job_id=JOB_ID,
        application_id=APPLICATION_ID,
        mode=OperationMode.REVIEW_AND_SUBMIT,
        resume_id=RESUME_ID,
        warnings=warnings,
        fields=(_field("first_name", "First name", "Eslam"),),
    )


def _checkpoint(url: str) -> ExecutionCheckpoint:
    return ExecutionCheckpoint(
        application_id=APPLICATION_ID,
        session_id=SESSION_ID,
        step_index=1,
        url=url,
        phase=ExecutionPhase.AT_REVIEW,
        ats_name="generic",
        occurred_at=NOW,
    )


async def _reviewed(
    repository: InMemoryApplicationRepository,
    store: MemorySession,
    *,
    mode: OperationMode = OperationMode.REVIEW_AND_SUBMIT,
    status: ApplicationStatus = ApplicationStatus.READY_FOR_REVIEW,
) -> ApplicationRecord:
    """The row the API leaves behind once a run is sitting at review."""
    record = ApplicationRecord(
        id=APPLICATION_ID,
        candidate_id=CANDIDATE,
        job_id=JOB_ID,
        status=status,
        mode=mode,
        idempotency_key="idem-submission",
        attempt=1,
        submission_token=SUBMISSION_TOKEN,
        created_at=NOW,
        updated_at=NOW,
    )
    await repository.create(record)
    await store.commit()
    return record


async def _at_review(
    session: PlaywrightBrowserSession,
    url: str,
    *,
    plan: ApplicationPlan | None = None,
    fill: Sequence[tuple[str, str]] = STEP_TWO_ANSWERS,
    upload: bool = True,
) -> StartedRun:
    """Walk the real browser to the page a run stops on, and describe it.

    The form is the one extracted from the live page, so `submit()` and
    `detect_submission()` meet the same markup a fill would have met, and it is
    answered before the click: the vendor's own HTML validation blocks a form
    submission that leaves a required control empty, so a "review page" with
    blanks is a page that cannot be submitted at all rather than one the vendor
    refuses.

    The adapter is the session's own recorder, not a second one. A run that
    filled the page through one adapter and submitted through another could not
    prove that the control it clicked was the one it filled.
    """
    await session.navigate(url)
    form = await session.extract_form(step_index=1)
    if upload:
        await session.upload_resume(resume_id=str(RESUME_ID))
    for field_id, value in fill:
        await session.fill_field(field_id, value)
    return StartedRun(
        session=session,  # type: ignore[arg-type]
        driver=_Driver(session),  # type: ignore[arg-type]
        adapter=session.adapter,  # type: ignore[arg-type]
        checkpoint=_checkpoint(url),
        form=form,
        plan=plan if plan is not None else _plan(),
    )


def _outcome(run: StartedRun, mode: OperationMode) -> FillOutcome:
    return FillOutcome(
        application_id=APPLICATION_ID,
        candidate_id=CANDIDATE,
        job_id=JOB_ID,
        status=ApplicationStatus.READY_FOR_REVIEW,
        mode=mode,
        plan=run.plan,
        checkpoint=run.checkpoint,
        attachments=(RESUME_ID,),
        fields_filled=(("first_name", "Eslam"),),
        steps_filled=(run.checkpoint.url,),
    )


def _request(
    run: StartedRun,
    *,
    job: Job,
    approval: ApprovalDecision | None,
    mode: OperationMode = OperationMode.REVIEW_AND_SUBMIT,
) -> SubmissionRequest:
    return SubmissionRequest(
        authorize=allow_fixture_submission,
        application_id=APPLICATION_ID,
        candidate_id=CANDIDATE,
        job_id=JOB_ID,
        mode=mode,
        job=job,
        outcome=_outcome(run, mode),
        run=run,
        approval=approval,
        resume_id=RESUME_ID,
    )


def _use_case(repository: InMemoryApplicationRepository, bus: RecordingEventBus) -> Any:
    return SubmitApplicationUseCase(
        check_policy=allow_fixture_submission,
        repository=repository,
        state_machine=ApplicationStateMachineAdapter(repository),
        events=bus,
        clock=FrozenClock(NOW),
    )


def _row(store: MemorySession) -> dict[str, Any]:
    """The application's row as committed."""
    return next(
        dict(row)
        for row in store.committed_rows("applications")
        if row["id"] == str(APPLICATION_ID)
    )


async def _received(base_url: str) -> list[dict[str, Any]]:
    """Every form the vendor was actually sent, newest last."""
    async with httpx.AsyncClient(base_url=base_url) as client:
        response = await client.get("/recorded-submissions")
    return list(response.json())


APPROVE = ApprovalDecision(approved=True)


# ---------------------------------------------------------------------------
# The harness adapter is the port
# ---------------------------------------------------------------------------


async def test_the_recording_adapter_is_the_port_and_answers_nothing_itself() -> None:
    """The harness conforms to `ATSAdapter`, and delegates every member.

    `runtime_checkable` proves only that an attribute exists, which is how a
    recorder went on answering the *retired* names while the engine called the
    current ones. So each member is called and the wrapped adapter is asked
    whether it saw it: a member that answered without delegating would leave
    `called` short.
    """
    spy = DelegatingSpy()
    recorder = RecordingATSAdapter(spy, _no_read_back)

    assert isinstance(recorder, ATSAdapter)
    assert [name for name in ATS_ADAPTER_MEMBERS if not hasattr(recorder, name)] == []
    assert [name for name in RETIRED_ADAPTER_MEMBERS if hasattr(recorder, name)] == []

    recorder.can_handle("https://ats.test/apply")
    for name in ("detect_application", "detect_captcha", "detect_auth_requirement"):
        await getattr(recorder, name)(None)
    await recorder.extract_form(None, step_index=0)
    await recorder.fill_field(
        None, _field("first_name", "First name", "Eslam"), "Eslam"
    )
    await recorder.navigate_next(None)
    assert await recorder.submit(None) is True
    assert await recorder.confirmation_text(None) == "spy confirmation"
    assert await recorder.detect_submission(None) is True

    assert recorder.name == spy.name
    assert recorder.host_patterns == spy.host_patterns
    assert recorder.capabilities == spy.capabilities
    assert spy.called == [
        "can_handle",
        "detect_application",
        "detect_captcha",
        "detect_auth_requirement",
        "extract_form",
        "fill_field",
        "navigate_next",
        "submit",
        "confirmation_text",
        "detect_submission",
    ]
    # The recorder's own observations are its contribution, not the vendor's.
    assert recorder.typed == [("first_name", "Eslam")]
    assert recorder.submit_calls == 1


async def test_the_submitting_adapter_is_the_one_that_filled_the_page(
    session: PlaywrightBrowserSession, ats: str
) -> None:
    """One adapter per page, so a click is provably a click on a filled form."""
    run = await _at_review(session, f"{ats}/step/2")

    assert run.adapter is session.adapter
    assert run.adapter.submit_calls == 0
    assert session.adapter.typed, "the adapter that submits never filled anything"


# ---------------------------------------------------------------------------
# The confirmed submission
# ---------------------------------------------------------------------------


async def test_the_click_lands_on_the_vendors_confirmation_page(
    session: PlaywrightBrowserSession,
    ats: str,
    repository: InMemoryApplicationRepository,
    store: MemorySession,
) -> None:
    """The whole irreversible act, end to end, against real markup.

    Everything asserted after the click is read from the live page: the
    confirmation text is what the vendor wrote and the URL is where the
    vendor's own form sent the browser.
    """
    review_url = f"{ats}/step/2"
    await _reviewed(repository, store)
    run = await _at_review(session, review_url)
    bus = RecordingEventBus()

    outcome = await _use_case(repository, bus).execute(
        _request(run, job=_job(review_url), approval=APPROVE)
    )

    assert outcome.submitted is True
    assert outcome.duplicate is False
    assert outcome.status is ApplicationStatus.SUBMITTED
    assert outcome.confirmation is not None
    assert outcome.confirmation.text == "Application received"
    # The vendor answers the POST in place rather than redirecting, so the
    # acknowledgement is the endpoint that took it - not a page it moved to.
    assert outcome.confirmation.url.endswith("/submit")
    assert outcome.confirmation.captured_at == NOW
    assert outcome.confirmation.screenshot.endswith("confirmation.png")
    assert session.adapter.submit_calls == 1
    assert session.page.url.endswith("/submit")
    assert bus.transitions() == ["user_approved", "submission_confirmed"]


async def test_the_vendor_receives_the_values_the_run_filled(
    session: PlaywrightBrowserSession,
    ats: str,
    repository: InMemoryApplicationRepository,
    store: MemorySession,
) -> None:
    """A confirmation page is not proof of a submission; the posted form is.

    A click that reached a vendor which then discarded the form would leave the
    browser on a confirmation page all the same. So the request body is what is
    checked - the reviewer's question is whether the *answers* arrived, and only
    the vendor saw them.
    """
    review_url = f"{ats}/step/2"
    await _reviewed(repository, store)
    run = await _at_review(session, review_url)

    await _use_case(repository, RecordingEventBus()).execute(
        _request(run, job=_job(review_url), approval=APPROVE)
    )

    received = await _received(ats)
    assert len(received) == 1
    fields = received[0]["fields"]
    assert fields["referral"] == "A colleague's referral"
    assert fields["years_python"] == "8"
    assert fields["employment_type"] == "full_time"
    assert fields["resume"] == "resume-submission.pdf"


async def test_the_row_records_the_confirmation_and_the_humans_decision(
    session: PlaywrightBrowserSession,
    ats: str,
    repository: InMemoryApplicationRepository,
    store: MemorySession,
) -> None:
    """§53/§54: what an audit reads back is what the vendor said and who decided."""
    review_url = f"{ats}/step/2"
    await _reviewed(repository, store)
    run = await _at_review(session, review_url)

    await _use_case(repository, RecordingEventBus()).execute(
        _request(
            run,
            job=_job(review_url),
            approval=ApprovalDecision(
                approved=True, eeo_legal=APPROVED, notes="reviewed"
            ),
        )
    )

    row = _row(store)
    assert row["status"] == "SUBMITTED"
    assert row["submitted_at"] == NOW
    assert row["status_changed_at"] == NOW
    assert row["confirmation_reference"].endswith("/submit")
    evidence = row["confirmation_evidence"]
    assert evidence["text"] == "Application received"
    assert evidence["approval"] == {
        "approved": True,
        "eeo_legal": "approved",
        "notes": "reviewed",
        "source": "review",
    }


# ---------------------------------------------------------------------------
# The human review gate
# ---------------------------------------------------------------------------


async def test_without_an_approval_the_vendor_is_never_clicked(
    session: PlaywrightBrowserSession,
    ats: str,
    repository: InMemoryApplicationRepository,
    store: MemorySession,
) -> None:
    """The absolute gate: no decision, no click, and no half-state either."""
    review_url = f"{ats}/step/2"
    await _reviewed(repository, store)
    run = await _at_review(session, review_url)
    bus = RecordingEventBus()

    with pytest.raises(NeedsUserActionError):
        await _use_case(repository, bus).execute(
            _request(run, job=_job(review_url), approval=None)
        )

    row = _row(store)
    assert row["status"] == "READY_FOR_REVIEW"
    assert row.get("failure_evidence") is None
    assert bus.transitions() == []
    assert session.adapter.submit_calls == 0
    # The browser is still on the review page: nothing was submitted.
    assert session.page.url == review_url
    assert await _received(ats) == []


async def test_a_declined_submission_is_a_gate_and_not_a_failure(
    session: PlaywrightBrowserSession,
    ats: str,
    repository: InMemoryApplicationRepository,
    store: MemorySession,
) -> None:
    """An explicit "no" is a decision, so it refuses the same way and records nothing."""
    review_url = f"{ats}/step/2"
    await _reviewed(repository, store)
    run = await _at_review(session, review_url)

    with pytest.raises(NeedsUserActionError):
        await _use_case(repository, RecordingEventBus()).execute(
            _request(
                run, job=_job(review_url), approval=ApprovalDecision(approved=False)
            )
        )

    row = _row(store)
    assert row["status"] == "READY_FOR_REVIEW"
    assert row.get("failure_evidence") is None
    assert session.adapter.submit_calls == 0
    assert await _received(ats) == []


# ---------------------------------------------------------------------------
# The checklist
# ---------------------------------------------------------------------------


async def test_an_unanswered_required_question_refuses_before_the_vendor(
    session: PlaywrightBrowserSession,
    ats: str,
    repository: InMemoryApplicationRepository,
    store: MemorySession,
) -> None:
    """A field the vendor demands and the prepared answer leaves blank is a question, not a failure.

    Nothing has been sent, nothing has broken, and the vendor has seen
    none of it, so the answer belongs to the human (spec §30, §53). The
    application stays reviewable and *no failure evidence is written*: a
    `FAILED` row with a screenshot and a DOM dump would tell the
    candidate the employer refused something that never reached the
    employer.
    """
    review_url = f"{ats}/step/2"
    await _reviewed(repository, store)
    incomplete = ApplicationPlan(
        job_id=JOB_ID,
        application_id=APPLICATION_ID,
        mode=OperationMode.REVIEW_AND_SUBMIT,
        resume_id=RESUME_ID,
        fields=(_field("referral", "How did you hear about us?", ""),),
    )
    run = await _at_review(session, review_url, plan=incomplete)

    with pytest.raises(NeedsUserActionError) as exc:
        await _use_case(repository, RecordingEventBus()).execute(
            _request(run, job=_job(review_url), approval=APPROVE)
        )

    codes = [failure["code"] for failure in exc.value.details["failures"]]
    assert codes == ["required_unanswered"]
    assert "referral" in str(exc.value)
    # Asked, with a prompt the review screen can put in front of them.
    assert exc.value.prompt
    # Nothing failed, so nothing is recorded as one.
    row = _row(store)
    assert row["status"] == "READY_FOR_REVIEW"
    # The in-memory repo only writes the `error` column when a failure is
    # recorded, so its absence is the proof that none was.
    assert "error" not in row
    assert "failure_evidence" not in row
    assert session.adapter.submit_calls == 0
    assert session.page.url == review_url
    assert await _received(ats) == []


async def test_an_unresolved_plan_warning_refuses_before_the_vendor(
    session: PlaywrightBrowserSession,
    ats: str,
    repository: InMemoryApplicationRepository,
    store: MemorySession,
) -> None:
    """A warning the planner raised is the candidate's to clear, not the agent's."""
    review_url = f"{ats}/step/2"
    await _reviewed(repository, store)
    warned = _plan(warnings=("the sponsorship box needs the candidate's eye",))
    run = await _at_review(session, review_url, plan=warned)

    with pytest.raises(PermanentError) as exc:
        await _use_case(repository, RecordingEventBus()).execute(
            _request(run, job=_job(review_url), approval=APPROVE)
        )

    assert [failure["code"] for failure in exc.value.details["failures"]] == [
        "unresolved_warning"
    ]
    assert "needs the candidate" in _row(store)["error"]
    assert session.adapter.submit_calls == 0
    assert session.page.url == review_url


async def test_a_checkbox_only_the_candidate_may_check_is_left_unchecked(
    session: PlaywrightBrowserSession,
    ats: str,
    repository: InMemoryApplicationRepository,
    store: MemorySession,
) -> None:
    """The real box stays as the candidate left it, because the answer left it alone.

    `_at_review` deliberately does not tick `#sponsorship`: the refusal is
    about an answer that says the box was ticked, so the box on the page is
    untouched either way and the row is what proves the claim was refused.
    """
    review_url = f"{ats}/step/2"
    await _reviewed(repository, store)
    with_checkbox = ApplicationPlan(
        job_id=JOB_ID,
        application_id=APPLICATION_ID,
        mode=OperationMode.REVIEW_AND_SUBMIT,
        resume_id=RESUME_ID,
        fields=(
            _field(
                "sponsorship",
                "I require visa sponsorship",
                "yes",
                kind=FieldKind.CHECKBOX,
                origin=FieldOrigin.GENERATED_FROM_CV_AND_JD,
            ),
        ),
    )
    run = await _at_review(session, review_url, plan=with_checkbox)

    with pytest.raises(PermanentError) as exc:
        await _use_case(repository, RecordingEventBus()).execute(
            _request(run, job=_job(review_url), approval=APPROVE)
        )

    assert [failure["code"] for failure in exc.value.details["failures"]] == [
        "checkbox_not_user_provided"
    ]
    assert await session.page.locator("#sponsorship").is_checked() is False
    assert session.adapter.submit_calls == 0
    assert await _received(ats) == []


async def test_a_salary_or_demographic_answer_the_system_owns_is_refused(
    session: PlaywrightBrowserSession,
    ats: str,
    repository: InMemoryApplicationRepository,
    store: MemorySession,
) -> None:
    """Salary, EEO and LEGAL prose the candidate never wrote (spec §91).

    A system-stated salary expectation and an inferred demographic answer are
    both things a human never said, so the checklist refuses each one by name
    however plausible the origin looks.

    It refuses by *asking*, not by failing: the candidate has not answered,
    nothing has reached the vendor, and a `FAILED` row with the employer's
    screenshot on it would describe a refusal that never happened. The field
    names and the prompt are what the review screen needs to say "you".
    """
    review_url = f"{ats}/step/2"
    await _reviewed(repository, store)
    protected = ApplicationPlan(
        job_id=JOB_ID,
        application_id=APPLICATION_ID,
        mode=OperationMode.REVIEW_AND_SUBMIT,
        resume_id=RESUME_ID,
        fields=(
            _field(
                "expected_salary",
                "What salary do you expect?",
                "120000 EGP per month",
                category=QuestionCategory.SALARY,
                origin=FieldOrigin.GENERATED_FROM_CV_AND_JD,
                required=False,
            ),
            _field(
                "ethnicity",
                "Ethnicity",
                "Egyptian",
                kind=FieldKind.SELECT,
                category=QuestionCategory.EEO,
                origin=FieldOrigin.CV_FACT,
                required=False,
            ),
            _field(
                "work_authorisation",
                "Are you legally authorised to work?",
                "Yes",
                category=QuestionCategory.LEGAL,
                origin=FieldOrigin.PROFILE,
                required=False,
            ),
        ),
    )
    run = await _at_review(session, review_url, plan=protected)

    with pytest.raises(NeedsUserActionError) as exc:
        await _use_case(repository, RecordingEventBus()).execute(
            _request(run, job=_job(review_url), approval=APPROVE)
        )

    failures = exc.value.details["failures"]
    assert [failure["code"] for failure in failures] == ["answer_not_user_provided"] * 3
    assert [failure["field_id"] for failure in failures] == [
        "expected_salary",
        "ethnicity",
        "work_authorisation",
    ]
    assert "expected_salary" in str(exc.value)
    assert session.adapter.submit_calls == 0
    row = _row(store)
    assert row["status"] == "READY_FOR_REVIEW"
    assert "error" not in row
    assert "failure_evidence" not in row
    assert session.page.url == review_url
    assert await _received(ats) == []


async def test_an_optional_question_left_blank_does_not_block_the_submission(
    session: PlaywrightBrowserSession,
    ats: str,
    repository: InMemoryApplicationRepository,
    store: MemorySession,
) -> None:
    """A question the form asked *optionally* is information, not a refusal (spec §53).

    The planner warns about every field the candidate has yet to answer,
    required and optional alike, and a submit that read those warnings as
    failures would be refused for ever on a form that asked something the
    candidate chose not to say. So the checklist blocks on required
    fields only, and this one reaches the vendor - the warning stays on
    the review screen, where it belongs.

    The warning text is the planner's own (`planner.py:_warnings`), because
    that is what a real application carries into this check.
    """
    review_url = f"{ats}/step/2"
    await _reviewed(repository, store)
    optional = ApplicationPlan(
        job_id=JOB_ID,
        application_id=APPLICATION_ID,
        mode=OperationMode.REVIEW_AND_SUBMIT,
        resume_id=RESUME_ID,
        warnings=("1 questions need the candidate's own answer",),
        fields=(
            _field(
                "newsletter",
                "Subscribe to our newsletter",
                "",
                origin=FieldOrigin.NEEDS_USER,
                required=False,
            ),
        ),
    )
    run = await _at_review(session, review_url, plan=optional)

    submission = await _use_case(repository, RecordingEventBus()).execute(
        _request(run, job=_job(review_url), approval=APPROVE)
    )

    assert submission.submitted is True
    assert session.adapter.submit_calls == 1
    assert _row(store)["status"] == "SUBMITTED"
    assert await _received(ats) != []


async def test_a_form_on_another_domain_is_refused(
    session: PlaywrightBrowserSession,
    ats: str,
    repository: InMemoryApplicationRepository,
    store: MemorySession,
) -> None:
    """The posting's own domain is the check: a form elsewhere is never submitted."""
    review_url = f"{ats}/step/2"
    await _reviewed(repository, store)
    run = await _at_review(session, review_url)
    elsewhere = _job("https://jobs.example.test/apply/77")

    with pytest.raises(PermanentError) as exc:
        await _use_case(repository, RecordingEventBus()).execute(
            _request(run, job=elsewhere, approval=APPROVE)
        )

    assert [failure["code"] for failure in exc.value.details["failures"]] == [
        "wrong_destination"
    ]
    assert session.adapter.submit_calls == 0
    assert session.page.url == review_url


# ---------------------------------------------------------------------------
# The compare-and-set
# ---------------------------------------------------------------------------


async def test_a_second_submit_is_a_duplicate_and_not_a_second_click(
    session: PlaywrightBrowserSession,
    ats: str,
    repository: InMemoryApplicationRepository,
    store: MemorySession,
) -> None:
    """The vendor's control is clicked once. A replay reports the first result."""
    review_url = f"{ats}/step/2"
    await _reviewed(repository, store)
    run = await _at_review(session, review_url)
    use_case = _use_case(repository, RecordingEventBus())

    first = await use_case.execute(
        _request(run, job=_job(review_url), approval=APPROVE)
    )
    second = await use_case.execute(
        _request(run, job=_job(review_url), approval=APPROVE)
    )

    assert (first.submitted, first.duplicate) == (True, False)
    assert second.duplicate is True
    assert second.status is ApplicationStatus.SUBMITTED
    assert session.adapter.submit_calls == 1
    assert len(await _received(ats)) == 1
    assert _row(store)["status"] == "SUBMITTED"


# ---------------------------------------------------------------------------
# §54: no confirmation is never an inferred success
# ---------------------------------------------------------------------------


async def test_a_vendor_that_confirms_nothing_leaves_it_uncertain(
    session: PlaywrightBrowserSession,
    ats: str,
    repository: InMemoryApplicationRepository,
    store: MemorySession,
) -> None:
    """The click happened, the vendor took the form, and the page says nothing.

    Nothing here is stubbed: `/silent/apply` really posts and really navigates,
    and the page it lands on really carries no acknowledgement this system can
    read - the adapter's own `confirmation_text` returns empty on the live DOM.
    Only the candidate knows whether the vendor kept the application, so the
    row must not guess in either direction.
    """
    review_url = f"{ats}/silent/apply"
    await _reviewed(repository, store)
    run = await _at_review(session, review_url, fill=SILENT_ANSWERS, upload=False)

    outcome = await _use_case(repository, RecordingEventBus()).execute(
        _request(run, job=_job(review_url), approval=APPROVE)
    )

    # The click really happened and the vendor really took the form.
    assert session.adapter.submit_calls == 1
    assert session.page.url.endswith("/silent/submit")
    received = await _received(ats)
    assert received[0]["fields"] == dict(SILENT_ANSWERS)
    # And the page it answered with confirms nothing.
    assert await session.adapter.detect_submission(session.page) is False
    assert await session.adapter.confirmation_text(session.page) == ""

    assert outcome.submitted is False
    assert outcome.confirmation is None
    assert outcome.status is ApplicationStatus.SUBMISSION_UNCERTAIN
    row = _row(store)
    assert row["status"] == "SUBMISSION_UNCERTAIN"
    # Uncertain is not failed: nothing is wrong with the application, only with
    # what the system could see.
    assert row.get("failure_evidence") is None
    assert row.get("confirmation_evidence") is None


# ---------------------------------------------------------------------------
# §44: the evidence of a failure is persisted, not discarded
# ---------------------------------------------------------------------------


async def test_a_page_with_no_submit_control_fails_with_a_screenshot_and_its_dom(
    session: PlaywrightBrowserSession,
    ats: str,
    repository: InMemoryApplicationRepository,
    store: MemorySession,
) -> None:
    """The first step of a multi-step form has no submit control at all.

    The real adapter finds nothing to click, and the row carries a photograph
    of the page and the page's own HTML, so the candidate can see where the run
    actually stopped instead of a bare error string.
    """
    first_step = f"{ats}/"
    await _reviewed(repository, store)
    run = await _at_review(session, first_step, fill=(), upload=False)

    with pytest.raises(PermanentError):
        await _use_case(repository, RecordingEventBus()).execute(
            _request(run, job=_job(first_step), approval=APPROVE)
        )

    row = _row(store)
    assert row["status"] == "FAILED"
    assert "no submit control" in row["error"]
    evidence = row["failure_evidence"]
    assert "no submit control" in evidence["error"]
    assert evidence["screenshot"].endswith("failure.png")
    assert "Senior Backend Engineer" in evidence["dom"]
    assert session.adapter.submit_calls == 0


async def test_a_vendor_server_error_fails_with_the_employers_own_page(
    session: PlaywrightBrowserSession,
    ats: str,
    repository: InMemoryApplicationRepository,
    store: MemorySession,
) -> None:
    """The employer's server answered 503: there is no control to click, and the
    evidence is the vendor's apology rather than a paraphrase of it.

    A bare error string would tell the candidate nothing they could act on, so
    what §44 requires is persisted here is the page the employer actually
    served - its own words, in its own markup.
    """
    broken_url = f"{ats}/broken/apply"
    await _reviewed(repository, store)
    run = await _at_review(session, broken_url, fill=(), upload=False)
    assert await session.page.locator("#error").inner_text()

    with pytest.raises(PermanentError):
        await _use_case(repository, RecordingEventBus()).execute(
            _request(run, job=_job(broken_url), approval=APPROVE)
        )

    row = _row(store)
    assert row["status"] == "FAILED"
    evidence = row["failure_evidence"]
    assert evidence["screenshot"].endswith("failure.png")
    assert "temporarily unavailable" in evidence["dom"]
    assert "no submit control" in evidence["error"]
    assert session.adapter.submit_calls == 0


# ---------------------------------------------------------------------------
# The mode ladder
# ---------------------------------------------------------------------------


async def test_a_fill_only_run_never_reaches_the_vendor(
    session: PlaywrightBrowserSession,
    ats: str,
    repository: InMemoryApplicationRepository,
    store: MemorySession,
) -> None:
    """`FILL_ONLY` fills and stops. The refusal names the mode, not the form."""
    review_url = f"{ats}/step/2"
    await _reviewed(repository, store, mode=OperationMode.FILL_ONLY)
    run = await _at_review(session, review_url)

    with pytest.raises(PermanentError) as exc:
        await _use_case(repository, RecordingEventBus()).execute(
            _request(
                run,
                job=_job(review_url),
                approval=APPROVE,
                mode=OperationMode.FILL_ONLY,
            )
        )

    assert "FILL_ONLY" in str(exc.value)
    assert _row(store)["status"] == "READY_FOR_REVIEW"
    assert session.adapter.submit_calls == 0
    assert session.page.url == review_url


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


async def _no_read_back(_field_id: str) -> str:
    """A stand-in for the DOM read-back, for the non-browser conformance test."""
    return "Eslam"
