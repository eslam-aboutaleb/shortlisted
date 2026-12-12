"""Submit safety: the click is serialised, and refusing is not failing.

Spec §30, §44, §53, §54. Three of the ways a submission reaches an
employer twice are closed here rather than in the browser suite:

* two submits that arrive together. The guard is taken before the click
  and held across the compare-and-set, so the second one waits, re-reads
  the row under the guard, and answers `duplicate` - it does not click
  beside the first one;
* a submit that reads a row *before* it waits. The row is read again
  inside the guard, because the status the request started with is not
  the status the row is in when it finally gets to click;
* a checklist refusal recorded as a vendor failure. A required field the
  candidate has not answered, or a salary the planner derived, is a
  question for a human and writes no failure evidence; only a refusal
  that happened with the vendor involved lands in `FAILED`.

These run against the in-memory repository and the real state machine
with fake browser doubles, so they do not need a browser at all - the
real vendor page is `tests/browser/test_submission.py`, and the real
HTTP stack with its middleware is
`tests/integration/test_applications_api.py`.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from tests.fixtures.submission_policy import allow_fixture_submission

from app.application.application.execute import FillOutcome, StartedRun
from app.application.application.interrupts import (
    ExecutionCheckpoint,
    ExecutionPhase,
)
from app.application.application.planner import (
    ApplicationPlan,
    FieldOrigin,
    PlannedField,
)
from app.application.application.runs import RunRegistry
from app.application.application.submit import (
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
    ApplicationField,
    ApplicationForm,
    ApplicationRecord,
    DomainEvent,
    FieldKind,
    OperationMode,
)
from app.infrastructure.application.state_machine import ApplicationStateMachineAdapter
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.repositories.in_memory.application import (
    InMemoryApplicationRepository,
)

pytestmark = pytest.mark.unit

CANDIDATE = CandidateId("candidate-submit-safety")
JOB_ID = JobId("55555555-5555-5555-8555-555555555555")
APPLICATION_ID = ApplicationId("66666666-6666-6666-8666-666666666666")
RESUME_ID = ResumeId("resume-submit-safety")
SESSION_ID = SessionId("session-submit-safety")
SUBMISSION_TOKEN = "token-submit-safety"
NOW = datetime(2026, 5, 4, 8, 0, tzinfo=UTC)
REVIEW_URL = "https://boards.example.test/jobs/1/review"


def _job() -> Job:
    """A posting whose apply URL is the form's own host."""
    return Job(
        id=JOB_ID,
        source="greenhouse",
        source_job_id="gh-77",
        title="Senior Backend Engineer",
        company="Example Labs",
        company_normalized="example labs",
        description="Distributed systems in Python.",
        apply_url=REVIEW_URL,
    )


def _plan(
    *,
    fields: tuple[PlannedField, ...] = (),
    warnings: tuple[str, ...] = (),
) -> ApplicationPlan:
    return ApplicationPlan(
        job_id=JOB_ID,
        application_id=APPLICATION_ID,
        mode=OperationMode.REVIEW_AND_SUBMIT,
        resume_id=RESUME_ID,
        warnings=warnings,
        fields=fields or (_field("first_name", "First name", "Eslam"),),
    )


def _field(
    field_id: str,
    label: str,
    answer: str,
    *,
    required: bool = True,
    origin: FieldOrigin = FieldOrigin.PROFILE,
    category: QuestionCategory = QuestionCategory.PERSONAL,
) -> PlannedField:
    return PlannedField(
        field_id=field_id,
        label=label,
        kind=FieldKind.TEXT,
        required=required,
        category=category,
        answer=answer,
        origin=origin,
        confidence=0.95,
    )


@dataclass
class _Driver:
    """The page a submit is clicked through."""

    page: Any = field(default_factory=lambda: SimpleNamespace(url=REVIEW_URL))


@dataclass
class FakeAdapter:
    """An adapter that counts its clicks and can hold one open.

    `release` is what makes a concurrency test meaningful rather than
    merely sequential: with the click held open, the second submit runs
    while the first one is still inside `submit()`.
    """

    submits: bool = True
    confirms: bool = True
    release: asyncio.Event | None = None
    submit_calls: int = 0

    async def submit(self, page: Any) -> bool:
        self.submit_calls += 1
        if self.release is not None:
            await self.release.wait()
        return self.submits

    async def detect_submission(self, page: Any) -> bool:
        return self.confirms

    async def confirmation_text(self, page: Any) -> str:
        return "We received your application."


@dataclass
class FakeSession:
    """A session that counts its closes and can be told to refuse one."""

    refuses: bool = False
    closed: int = 0

    async def close(self) -> None:
        self.closed += 1
        if self.refuses:
            raise RuntimeError("browser already gone")

    async def capture_state(self, *, label: str) -> str:
        return f"{label}-screenshot"


class _ReadingRepository(InMemoryApplicationRepository):
    """The application store, recording which submit read its row.

    A submit reads its row before it takes the guard and again once it
    holds it, so "the second submit has read" plus "the first is inside
    its click" pins the pair exactly: with the click held open, the
    guard is held, and the second submit can be waiting at the guard and
    nowhere else.
    """

    def __init__(self, session: MemorySession) -> None:
        super().__init__(session)
        self.readers: list[str] = []

    async def get_by_id(self, application_id: ApplicationId) -> ApplicationRecord | None:
        task = asyncio.current_task()
        if task is not None:
            self.readers.append(task.get_name())
        return await super().get_by_id(application_id)


class RecordingEventBus:
    """The event bus, recording the timeline the candidate's UI would show."""

    def __init__(self) -> None:
        self.published: list[DomainEvent] = []

    async def publish(self, event: DomainEvent) -> None:
        self.published.append(event)


def _checkpoint() -> ExecutionCheckpoint:
    return ExecutionCheckpoint(
        application_id=APPLICATION_ID,
        session_id=SESSION_ID,
        step_index=1,
        url=REVIEW_URL,
        phase=ExecutionPhase.AT_REVIEW,
        ats_name="recording",
        occurred_at=NOW,
        filled_field_ids=("first_name",),
    )


async def _stored(
    repository: InMemoryApplicationRepository,
    status: ApplicationStatus = ApplicationStatus.READY_FOR_REVIEW,
) -> ApplicationRecord:
    """The row the API leaves behind once a run is sitting at review."""
    record = ApplicationRecord(
        id=APPLICATION_ID,
        candidate_id=CANDIDATE,
        job_id=JOB_ID,
        status=status,
        mode=OperationMode.REVIEW_AND_SUBMIT,
        idempotency_key="idem-submit-safety",
        attempt=1,
        submission_token=SUBMISSION_TOKEN,
        created_at=NOW,
        updated_at=NOW,
    )
    await repository.create(record)
    return record


def _outcome(adapter: FakeAdapter, plan: ApplicationPlan) -> FillOutcome:
    return FillOutcome(
        application_id=APPLICATION_ID,
        candidate_id=CANDIDATE,
        job_id=JOB_ID,
        status=ApplicationStatus.READY_FOR_REVIEW,
        mode=OperationMode.REVIEW_AND_SUBMIT,
        plan=plan,
        checkpoint=_checkpoint(),
        attachments=(RESUME_ID,),
        fields_filled=("first_name",),
        steps_filled=("first step",),
    )


def _run(adapter: FakeAdapter, session: FakeSession, plan: ApplicationPlan) -> StartedRun:
    return StartedRun(
        session=session,  # type: ignore[arg-type]
        driver=_Driver(),  # type: ignore[arg-type]
        adapter=adapter,  # type: ignore[arg-type]
        checkpoint=_checkpoint(),
        form=_form(),
        plan=plan,
    )


def _form() -> ApplicationForm:
    """A one-page form that ends in a submit control - i.e. a review page."""
    return ApplicationForm(
        fields=(
            ApplicationField(
                field_id="first_name",
                label="First name",
                kind=FieldKind.TEXT,
                required=True,
                input_type="text",
            ),
        ),
        submit_label="Submit application",
        has_file_input=False,
    )


#: The human's decision, as the review screen sends it.
APPROVE = ApprovalDecision(approved=True)


def _request(
    adapter: FakeAdapter,
    session: FakeSession,
    *,
    plan: ApplicationPlan | None = None,
    approval: ApprovalDecision | None = APPROVE,
    submit_guard: Any = None,
) -> SubmissionRequest:
    chosen = plan if plan is not None else _plan()
    return SubmissionRequest(
        authorize=allow_fixture_submission,
        application_id=APPLICATION_ID,
        candidate_id=CANDIDATE,
        job_id=JOB_ID,
        mode=OperationMode.REVIEW_AND_SUBMIT,
        job=_job(),
        outcome=_outcome(adapter, chosen),
        run=_run(adapter, session, chosen),
        approval=approval,
        resume_id=RESUME_ID,
        submit_guard=submit_guard,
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
    return next(
        dict(row)
        for row in store.committed_rows("applications")
        if row["id"] == str(APPLICATION_ID)
    )


async def _commit(store: MemorySession) -> None:
    """Land the staged row, as the API's transaction would."""
    await store.commit()


async def test_policy_change_after_approval_blocks_the_click_without_recording_vendor_failure():
    store = MemorySession()
    repository = InMemoryApplicationRepository(store)
    await _stored(repository)
    await _commit(store)
    adapter = FakeAdapter()
    calls = []

    async def current_policy(request):
        calls.append(request.application_id)
        if len(calls) == 2:
            raise NeedsUserActionError("Employer was excluded during review")

    case = SubmitApplicationUseCase(
        repository=repository,
        state_machine=ApplicationStateMachineAdapter(repository),
        events=RecordingEventBus(),
        clock=FrozenClock(NOW),
        check_policy=current_policy,
    )
    with pytest.raises(NeedsUserActionError, match="excluded"):
        await case.execute(_request(adapter, FakeSession()))
    assert len(calls) == 2
    assert adapter.submit_calls == 0
    assert (await repository.get_by_id(APPLICATION_ID)).status is not ApplicationStatus.FAILED


@pytest.mark.parametrize("field", ["candidate_id", "job_id"])
async def test_submission_service_rejects_foreign_context_before_reporting_a_duplicate(field):
    store = MemorySession()
    repository = InMemoryApplicationRepository(store)
    await _stored(repository, status=ApplicationStatus.SUBMITTED)
    await _commit(store)
    adapter = FakeAdapter()
    request = replace(_request(adapter, FakeSession()), **{field: "foreign"})
    with pytest.raises(PermanentError):
        await _use_case(repository, RecordingEventBus()).execute(request)
    assert adapter.submit_calls == 0


async def test_refreshed_listing_cannot_reuse_a_plan_from_the_old_description():
    from app.domain.common.text_norm import stable_hash

    store = MemorySession()
    repository = InMemoryApplicationRepository(store)
    await _stored(repository)
    await _commit(store)
    adapter = FakeAdapter()
    # Another request has already refreshed the stored job, so comparing the
    # source response only with the current job would miss this change.
    plan = replace(_plan(), listing_content_hash=stable_hash("Previous role requirements"))
    request = _request(adapter, FakeSession(), plan=plan)
    with pytest.raises(NeedsUserActionError, match="changed since planning"):
        await _use_case(repository, RecordingEventBus()).execute(request)
    assert adapter.submit_calls == 0
    assert (await repository.get_by_id(APPLICATION_ID)).status is ApplicationStatus.READY_FOR_REVIEW


# ---------------------------------------------------------------------------
# One click, however many submits
# ---------------------------------------------------------------------------


async def test_two_submits_that_arrive_together_click_the_vendor_once() -> None:
    """The guard is what makes the second submit a duplicate instead of a click.

    The click is held open, so the second request reaches the guard while
    the first is still inside `submit()`. It waits, re-reads the row under
    the guard, finds it `SUBMITTED`, and answers `duplicate` - the vendor
    receives one form and the candidate is told the same thing twice
    rather than the employer receiving it twice.

    The compare-and-set is deliberately not exercised by this: it is the
    second line of defence, and a test that relied on it to stop a second
    click would be a test of the safety net rather than of the guard.

    The read log is how the pair's position is observed. The second
    submit's read is only reachable while the first one holds the guard,
    because the click is held open for as long as the guard is held -
    so "the click is inside `submit()`" plus "the second submit has read
    its row" is the second submit waiting at the guard and nowhere else.
    """
    store = MemorySession()
    repository = _ReadingRepository(store)
    await _stored(repository)
    await _commit(store)
    bus = RecordingEventBus()
    adapter = FakeAdapter(release=asyncio.Event())
    session = FakeSession()
    registry = RunRegistry()
    guard = registry.submit_guard(APPLICATION_ID)
    request = _request(adapter, session, submit_guard=guard)

    first = asyncio.create_task(_use_case(repository, bus).execute(request), name="first")
    second = asyncio.create_task(
        _use_case(repository, RecordingEventBus()).execute(request), name="second"
    )
    for _ in range(100):
        await asyncio.sleep(0)
        if adapter.submit_calls == 1 and "second" in repository.readers:
            break
    # The click is held open, and the second submit read its row while
    # the guard was still held - which is to say it is waiting for it.
    assert adapter.submit_calls == 1
    assert "second" in repository.readers

    adapter.release.set()
    won, duplicated = await asyncio.gather(first, second)

    assert won.duplicate is False
    assert adapter.submit_calls == 1, "the second submit waited for the click"
    assert duplicated.duplicate is True
    assert duplicated.submitted is True
    assert duplicated.status is ApplicationStatus.SUBMITTED
    assert _row(store)["status"] == "SUBMITTED"
    # One application, one submit, one confirmation.
    assert len(bus.published) == 2


async def test_a_request_that_read_its_row_before_waiting_still_clicks_once() -> None:
    """The status a submit *started* with is not the status it ends with.

    Both requests read `READY_FOR_REVIEW` before either of them did any
    work - which is what any two concurrent callers do. The row is read
    again under the guard, so the request that waited for the other one
    does not act on the status it read a moment too early.
    """
    store = MemorySession()
    repository = InMemoryApplicationRepository(store)
    await _stored(repository)
    await _commit(store)
    registry = RunRegistry()
    guard = registry.submit_guard(APPLICATION_ID)
    bus = RecordingEventBus()
    adapter = FakeAdapter()
    session = FakeSession()

    # Two requests built from the same read, then run one after the other.
    waiting = _request(adapter, session, submit_guard=guard)
    running = _request(adapter, session, submit_guard=guard)
    assert (await _use_case(repository, bus).execute(running)).duplicate is False

    second = await _use_case(repository, bus).execute(waiting)
    assert second.duplicate is True
    assert adapter.submit_calls == 1


async def test_a_guard_is_taken_per_application_not_once() -> None:
    """One application's submit must not wait on another's.

    A single lock for every application would serialise the whole
    process, and a lock keyed on nothing at all would serialise nothing.
    """
    registry = RunRegistry()
    first = registry.submit_guard(APPLICATION_ID)
    assert registry.submit_guard(APPLICATION_ID) is first
    assert registry.submit_guard(APPLICATION_ID) is not registry.submit_guard(
        ApplicationId("77777777-7777-7777-8777-777777777777")
    )


# ---------------------------------------------------------------------------
# A question is not a failure
# ---------------------------------------------------------------------------


async def test_a_required_field_the_candidate_has_not_filled_is_asked_for() -> None:
    """Nothing reached the vendor, so no failure is recorded (spec §30, §53)."""
    store = MemorySession()
    repository = InMemoryApplicationRepository(store)
    await _stored(repository)
    await _commit(store)
    plan = _plan(
        fields=(_field("referral", "How did you hear about us?", "", required=True),),
    )

    with pytest.raises(NeedsUserActionError) as raised:
        await _use_case(repository, RecordingEventBus()).execute(
            _request(FakeAdapter(), FakeSession(), plan=plan)
        )

    codes = [failure["code"] for failure in raised.value.details["failures"]]
    assert codes == ["required_unanswered"]
    assert "referral" in str(raised.value)
    assert raised.value.prompt
    row = _row(store)
    assert row["status"] == "READY_FOR_REVIEW"
    # The in-memory repository only writes the `error` column when a
    # failure is recorded, so its absence is the proof that none was.
    assert "error" not in row
    assert "failure_evidence" not in row


async def test_a_question_the_form_asked_optionally_does_not_block() -> None:
    """The planner warns about every outstanding question; only required ones block.

    A prepared application whose only unfinished business is a question the
    candidate chose not to answer carries the planner's own warning
    and is still submitted, because a refusal on it would be a refusal
    for ever.
    """
    store = MemorySession()
    repository = InMemoryApplicationRepository(store)
    await _stored(repository)
    await _commit(store)
    plan = _plan(
        fields=(
            _field(
                "newsletter",
                "Subscribe to our newsletter",
                "",
                required=False,
                origin=FieldOrigin.NEEDS_USER,
            ),
        ),
        warnings=("1 questions need the candidate's own answer",),
    )

    submission = await _use_case(repository, RecordingEventBus()).execute(
        _request(FakeAdapter(), FakeSession(), plan=plan)
    )

    assert submission.submitted is True
    assert submission.duplicate is False
    assert _row(store)["status"] == "SUBMITTED"


async def test_a_vendor_side_failure_still_records_failed_with_evidence() -> None:
    """A page with no submit control is a failure, and it is recorded (spec §44).

    The counterpart to the two above: the vendor *is* involved here, so
    the row carries the failure and its evidence and the candidate can
    see what the vendor said back.
    """
    store = MemorySession()
    repository = InMemoryApplicationRepository(store)
    await _stored(repository)
    await _commit(store)

    with pytest.raises(PermanentError):
        await _use_case(repository, RecordingEventBus()).execute(
            _request(FakeAdapter(submits=False), FakeSession())
        )

    row = _row(store)
    assert row["status"] == "FAILED"
    assert "submit control" in row["error"]
    assert row["failure_evidence"]["error"]


async def test_crashed_submission_is_not_clicked_again():
    from app.domain.common.errors import NeedsUserActionError

    store = MemorySession()
    repository = InMemoryApplicationRepository(store)
    await _stored(repository, status=ApplicationStatus.SUBMITTING)
    await _commit(store)
    adapter = FakeAdapter()
    request = _request(adapter, FakeSession())
    with pytest.raises(NeedsUserActionError, match="Reconcile"):
        await _use_case(repository, RecordingEventBus()).execute(request)
    assert adapter.submit_calls == 0


async def test_new_operation_cannot_bypass_uncertain_job_attempt():
    from app.application.application.recovery import refuse_unreconciled_job
    from app.domain.common.errors import NeedsUserActionError
    from app.infrastructure.db.uow import InMemoryUnitOfWork

    async with InMemoryUnitOfWork() as uow:
        record = await _stored(
            uow.repositories.applications, status=ApplicationStatus.SUBMISSION_UNCERTAIN
        )
        await uow.commit()
        with pytest.raises(NeedsUserActionError, match="Reconcile"):
            await refuse_unreconciled_job(uow, record.candidate_id, record.job_id)
