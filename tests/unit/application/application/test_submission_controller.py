"""The submission controller: what the row says afterwards (spec §30, §44, §45, §53, §54).

Submission is the one irreversible act in the system, so these tests are
about the *persisted* consequences of it rather than about the click:

* a crash between the `SUBMITTING` commit and the vendor's submit
  control must not leave an application that can never be submitted
  again and never lands in `FAILED`;
* a `SUBMITTED` row must carry the instant it was sent and the human's
  EEO/LEGAL disposition, because those are what an audit asks for;
* a failure must leave the screenshot, the DOM and the error on the row,
  not in a discarded exception (§44);
* a duplicate must be reported without a second submission (§45).

Everything is hand-written doubles over the in-memory repository: no
Playwright, no fake ATS server, no database. The vendor-facing flow is
covered by the browser suite; what matters here is that nothing reaches
the vendor twice and that every exit leaves the row honest.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

import pytest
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
    SKIPPED,
    ApprovalDecision,
    SubmissionRequest,
    SubmitApplicationUseCase,
)
from app.domain.application.state_machine import ApplicationEvent, next_status
from app.domain.application_answer.classification import QuestionCategory
from app.domain.common.clock import FrozenClock
from app.domain.common.errors import NeedsUserActionError, PermanentError
from app.domain.common.ids import ApplicationId, CandidateId, JobId, ResumeId, SessionId
from app.domain.job.job import Job
from app.domain.ports import (
    ApplicationForm,
    ApplicationRecord,
    ApplicationStatus,
    DomainEvent,
    Event,
    FieldKind,
    OperationMode,
)
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.repositories.in_memory.application import (
    InMemoryApplicationRepository,
)

pytestmark = pytest.mark.unit

CANDIDATE = CandidateId("candidate-submission")
JOB_ID = JobId("11111111-1111-5111-8111-111111111111")
APPLICATION_ID = ApplicationId("22222222-2222-5222-8222-222222222222")
RESUME_ID = ResumeId("resume-1")
SESSION_ID = SessionId("session-1")
SUBMISSION_TOKEN = "token-abc"
APPLY_URL = "https://apply.example.test/apply/42"
CONFIRMATION_URL = "https://apply.example.test/apply/42/submitted"
CONFIRMATION_TEXT = "Application received"
CONFIRMATION_SHOT = "storage://screenshots/confirmation.png"
FAILURE_SHOT = "storage://screenshots/failure.png"
DOM = "<html><body><form>apply</form></body></html>"
NOW = datetime(2026, 3, 1, 9, 30, tzinfo=UTC)


# ---------------------------------------------------------------------------
# Doubles
# ---------------------------------------------------------------------------


class RecordingRepository:
    """The in-memory repository, plus a record of the atomic writes."""

    def __init__(self, session: MemorySession) -> None:
        self._inner = InMemoryApplicationRepository(session)
        self._session = session
        #: `(application_id, expected_status, token, confirmation)` per call.
        self.cas_calls: list[tuple[str, ApplicationStatus, str, Mapping[str, Any] | None]] = []
        self.cas_wins = True
        #: `(application_id, evidence, error)` per failure write.
        self.failure_writes: list[tuple[str, dict[str, Any], str]] = []

    async def get_by_id(self, application_id: ApplicationId) -> ApplicationRecord | None:
        return await self._inner.get_by_id(application_id)

    async def create(self, record: ApplicationRecord) -> ApplicationRecord:
        return await self._inner.create(record)

    async def update(self, record: ApplicationRecord) -> ApplicationRecord:
        return await self._inner.update(record)

    async def compare_and_set_submitted(
        self,
        application_id: ApplicationId,
        *,
        expected_status: ApplicationStatus,
        submission_token: str,
        confirmation: Mapping[str, Any] | None = None,
    ) -> bool:
        self.cas_calls.append(
            (str(application_id), expected_status, submission_token, confirmation)
        )
        if not self.cas_wins:
            return False
        return await self._inner.compare_and_set_submitted(
            application_id,
            expected_status=expected_status,
            submission_token=submission_token,
            confirmation=confirmation,
        )

    async def record_failure_evidence(
        self,
        application_id: ApplicationId,
        *,
        evidence: Mapping[str, Any],
        error: str,
    ) -> None:
        self.failure_writes.append((str(application_id), dict(evidence), error))
        row = await self._find(str(application_id))
        if row is None:
            return
        updated = dict(row)
        updated["failure_evidence"] = dict(evidence)
        updated["error"] = error
        await self._inner._replace({"id": str(application_id)}, updated)

    async def _find(self, application_id: str) -> dict[str, Any] | None:
        for row in self._session.committed_rows("applications"):
            if row["id"] == application_id:
                return row
        return None

    async def row(self) -> dict[str, Any]:
        row = await self._find(str(APPLICATION_ID))
        assert row is not None
        return row


class RecordingStateMachine:
    """A state machine that reports what it was asked to apply.

    It asks the real transition table, so the use case's cross-check
    (`applied != _expected(...)`) is exercised rather than rubber-stamped.
    """

    def __init__(self, repository: RecordingRepository) -> None:
        self._repository = repository
        self.applied: list[Event] = []

    async def transition(self, application_id: ApplicationId, event: Event) -> ApplicationStatus:
        self.applied.append(event)
        record = await self._repository.get_by_id(application_id)
        assert record is not None
        target = next_status(record.status, ApplicationEvent(event.value))
        await self._repository.update(replace(record, status=target))
        return target


class RecordingEventBus:
    def __init__(self) -> None:
        self.published: list[DomainEvent] = []

    async def publish(self, event: DomainEvent) -> None:
        self.published.append(event)

    def names(self) -> list[str]:
        return [event.payload.get("event", "") for event in self.published]


class FakePage:
    def __init__(self, url: str) -> None:
        self.url = url

    async def content(self) -> str:
        return DOM


class FakeAdapter:
    """Only the verbs the submission controller uses."""

    def __init__(self, *, submits: bool = True, confirms: bool = True) -> None:
        self.submits = submits
        self.confirms = confirms
        self.raises_on_submit = False
        self.submit_calls = 0

    async def submit(self, page: Any) -> bool:
        self.submit_calls += 1
        if self.raises_on_submit:
            raise TimeoutError("the vendor's submit control never responded")
        return self.submits

    async def detect_submission(self, page: Any) -> bool:
        return self.confirms

    async def confirmation_text(self, page: Any) -> str:
        return CONFIRMATION_TEXT


class FakeSession:
    def __init__(self) -> None:
        self.captures: list[str] = []

    async def capture_state(self, *, label: str) -> str:
        self.captures.append(label)
        return CONFIRMATION_SHOT if label == "confirmation" else FAILURE_SHOT


class FakeDriver:
    def __init__(self, page: FakePage) -> None:
        self.page = page

    @property
    def session_id(self) -> SessionId:
        return SESSION_ID

    @property
    def is_attached(self) -> bool:
        return True


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _job() -> Job:
    return Job(
        id=JOB_ID,
        source="greenhouse",
        source_job_id="gh-42",
        title="Senior Backend Engineer",
        company="Acme",
        company_normalized="acme",
        description="Distributed systems in Python.",
        apply_url=APPLY_URL,
    )


def _plan(*, warnings: tuple[str, ...] = ()) -> ApplicationPlan:
    return ApplicationPlan(
        job_id=JOB_ID,
        application_id=APPLICATION_ID,
        mode=OperationMode.REVIEW_AND_SUBMIT,
        resume_id=RESUME_ID,
        warnings=warnings,
        fields=(
            PlannedField(
                field_id="first_name",
                label="First name",
                kind=FieldKind.TEXT,
                required=True,
                category=QuestionCategory.PERSONAL,
                answer="Eslam",
                origin=FieldOrigin.PROFILE,
                confidence=0.98,
            ),
        ),
    )


def _checkpoint() -> ExecutionCheckpoint:
    return ExecutionCheckpoint(
        application_id=APPLICATION_ID,
        session_id=SESSION_ID,
        step_index=1,
        url=APPLY_URL,
        phase=ExecutionPhase.AT_REVIEW,
        ats_name="greenhouse",
        occurred_at=NOW,
    )


@dataclass
class Harness:
    use_case: SubmitApplicationUseCase
    repository: RecordingRepository
    machine: RecordingStateMachine
    bus: RecordingEventBus
    adapter: FakeAdapter
    session: FakeSession
    request: SubmissionRequest

    async def row(self) -> dict[str, Any]:
        return await self.repository.row()

    async def status(self) -> ApplicationStatus:
        return ApplicationStatus((await self.row())["status"])


async def _stored(repository: RecordingRepository, status: ApplicationStatus) -> ApplicationRecord:
    record = ApplicationRecord(
        id=APPLICATION_ID,
        candidate_id=CANDIDATE,
        job_id=JOB_ID,
        status=status,
        mode=OperationMode.REVIEW_AND_SUBMIT,
        idempotency_key="idem-1",
        attempt=1,
        submission_token=SUBMISSION_TOKEN,
        created_at=NOW,
        updated_at=NOW,
    )
    await repository.create(record)
    return record


async def _harness(
    *,
    status: ApplicationStatus = ApplicationStatus.READY_FOR_REVIEW,
    approval: ApprovalDecision | None = None,
    with_approval: bool = True,
    plan: ApplicationPlan | None = None,
    submits: bool = True,
    confirms: bool = True,
    with_run: bool = True,
    mode: OperationMode = OperationMode.REVIEW_AND_SUBMIT,
) -> Harness:
    session = MemorySession()
    repository = RecordingRepository(session)
    await _stored(repository, status)
    await session.commit()
    machine = RecordingStateMachine(repository)
    bus = RecordingEventBus()
    clock = FrozenClock(NOW)
    adapter = FakeAdapter(submits=submits, confirms=confirms)
    browser = FakeSession()
    page = FakePage(CONFIRMATION_URL)
    review_plan = plan if plan is not None else _plan()
    outcome = FillOutcome(
        application_id=APPLICATION_ID,
        candidate_id=CANDIDATE,
        job_id=JOB_ID,
        status=ApplicationStatus.READY_FOR_REVIEW,
        mode=mode,
        plan=review_plan,
        checkpoint=_checkpoint(),
        attachments=(RESUME_ID,),
    )
    run = (
        StartedRun(
            session=browser,
            driver=FakeDriver(page),
            adapter=adapter,
            checkpoint=_checkpoint(),
            form=ApplicationForm(is_final_step=True),
            plan=review_plan,
        )
        if with_run
        else None
    )
    request = SubmissionRequest(
        authorize=allow_fixture_submission,
        application_id=APPLICATION_ID,
        candidate_id=CANDIDATE,
        job_id=JOB_ID,
        mode=mode,
        job=_job(),
        outcome=outcome,
        run=run,
        approval=(
            approval
            if approval is not None
            else (ApprovalDecision(approved=True) if with_approval else None)
        ),
        resume_id=RESUME_ID,
    )
    use_case = SubmitApplicationUseCase(
        check_policy=allow_fixture_submission,
        repository=repository,
        state_machine=machine,
        events=bus,
        clock=clock,
    )
    return Harness(
        use_case=use_case,
        repository=repository,
        machine=machine,
        bus=bus,
        adapter=adapter,
        session=browser,
        request=request,
    )


def _approved(**kwargs: Any) -> ApprovalDecision:
    return ApprovalDecision(approved=True, **kwargs)


# ---------------------------------------------------------------------------
# Defect: a crash in SUBMITTING must not be a dead end
# ---------------------------------------------------------------------------


async def test_a_crashed_submission_resubmits_without_reapplying_the_approval() -> None:
    """A process that died between the SUBMITTING commit and the click.

    The persisted status is already `SUBMITTING`, and the transition
    table has no `SUBMITTING + USER_APPROVED` edge - re-applying the
    approval raises, and the raise used to happen outside the failure
    handler, so the application was neither submitted nor failed.
    """
    harness = await _harness(status=ApplicationStatus.SUBMITTING)

    outcome = await harness.use_case.execute(harness.request)

    assert outcome.submitted is True
    assert outcome.duplicate is False
    # No second approval: the machine saw only the confirmation.
    assert harness.machine.applied == []
    assert harness.bus.names() == ["submission_confirmed"]
    assert await harness.status() is ApplicationStatus.SUBMITTED


async def test_a_fresh_review_still_applies_the_approval_transition() -> None:
    """The other half of the same fix: the normal path is unchanged."""
    harness = await _harness(status=ApplicationStatus.READY_FOR_REVIEW)

    outcome = await harness.use_case.execute(harness.request)

    assert outcome.submitted is True
    assert [event.value for event in harness.machine.applied] == ["user_approved"]
    assert harness.bus.names() == ["user_approved", "submission_confirmed"]
    assert await harness.status() is ApplicationStatus.SUBMITTED


async def test_a_crashed_submission_records_no_failure() -> None:
    """A retry that succeeds must not leave failure evidence behind."""
    harness = await _harness(status=ApplicationStatus.SUBMITTING)

    await harness.use_case.execute(harness.request)

    row = await harness.row()
    assert row.get("failure_evidence") is None
    assert row.get("error") is None


# ---------------------------------------------------------------------------
# The compare-and-set
# ---------------------------------------------------------------------------


async def test_the_compare_and_set_asks_for_submitting_and_the_submission_token() -> None:
    harness = await _harness()

    await harness.use_case.execute(harness.request)

    assert len(harness.repository.cas_calls) == 1
    application_id, expected_status, token, _ = harness.repository.cas_calls[0]
    assert application_id == str(APPLICATION_ID)
    assert expected_status is ApplicationStatus.SUBMITTING
    assert token == SUBMISSION_TOKEN


async def test_a_losing_compare_and_set_reports_a_duplicate_without_a_second_submission() -> None:
    """Another actor won the token; the row already says what happened."""
    harness = await _harness()
    harness.repository.cas_wins = False

    outcome = await harness.use_case.execute(harness.request)

    assert outcome.duplicate is True
    assert outcome.status is ApplicationStatus.SUBMITTED
    assert harness.adapter.submit_calls == 1
    assert "submission_confirmed" not in harness.bus.names()
    assert harness.repository.failure_writes == []


async def test_an_already_submitted_application_is_a_duplicate_without_a_second_click() -> None:
    harness = await _harness(status=ApplicationStatus.SUBMITTED)

    outcome = await harness.use_case.execute(harness.request)

    assert outcome.duplicate is True
    assert harness.adapter.submit_calls == 0
    assert harness.machine.applied == []


# ---------------------------------------------------------------------------
# The confirmation evidence
# ---------------------------------------------------------------------------


async def test_the_eeo_legal_disposition_is_recorded_with_the_confirmation() -> None:
    """§53: the audit trail shows the human saw the EEO/LEGAL block."""
    harness = await _harness(
        approval=_approved(eeo_legal=APPROVED, notes="EEO block reviewed as shown"),
    )

    await harness.use_case.execute(harness.request)

    evidence = (await harness.row())["confirmation_evidence"]
    assert evidence["approval"] == {
        "approved": True,
        "eeo_legal": "approved",
        "source": "review",
        "notes": "EEO block reviewed as shown",
    }


async def test_a_skipped_disposition_is_recorded_too() -> None:
    harness = await _harness(approval=_approved(eeo_legal=SKIPPED))

    await harness.use_case.execute(harness.request)

    assert (await harness.row())["confirmation_evidence"]["approval"]["eeo_legal"] == "skipped"


async def test_the_submitted_at_is_the_confirmation_instant() -> None:
    """Not the wall clock of the write: when the vendor said it."""
    harness = await _harness()

    await harness.use_case.execute(harness.request)

    row = await harness.row()
    assert row["submitted_at"] == NOW
    assert row["status_changed_at"] == NOW


async def test_a_missing_confirmation_leaves_the_application_uncertain(monkeypatch) -> None:
    """§54: no confirmation is never `SUBMITTED`."""
    monkeypatch.setattr("app.application.application.submit.CONFIRMATION_WAIT_SECONDS", 0.0)
    harness = await _harness(confirms=False)

    outcome = await harness.use_case.execute(harness.request)

    assert outcome.submitted is False
    assert outcome.status is ApplicationStatus.SUBMISSION_UNCERTAIN
    row = await harness.row()
    assert row["status"] == "SUBMISSION_UNCERTAIN"
    assert row.get("failure_evidence") is None


async def test_a_confirmation_that_paints_after_the_click_still_counts(monkeypatch) -> None:
    """A single-page employer form shows its thank-you view a moment after the
    click; reading the page at the instant of the click is not a verdict."""
    monkeypatch.setattr("app.application.application.submit.CONFIRMATION_POLL_SECONDS", 0.0)
    harness = await _harness(confirms=True)
    seen = {"calls": 0}

    async def late(page: Any) -> bool:
        seen["calls"] += 1
        return seen["calls"] >= 3

    harness.adapter.detect_submission = late  # type: ignore[method-assign]

    outcome = await harness.use_case.execute(harness.request)

    assert outcome.submitted is True
    assert seen["calls"] == 3


# ---------------------------------------------------------------------------
# §44: the evidence of a failure is persisted, not discarded
# ---------------------------------------------------------------------------


async def test_a_missing_submit_control_records_the_evidence_and_fails() -> None:
    harness = await _harness(submits=False)

    with pytest.raises(PermanentError):
        await harness.use_case.execute(harness.request)

    row = await harness.row()
    assert row["status"] == "FAILED"
    evidence = row["failure_evidence"]
    assert evidence["screenshot"] == FAILURE_SHOT
    assert evidence["dom"] == DOM
    assert "no submit control" in evidence["error"]
    assert "no submit control" in row["error"]


async def test_an_adapter_timeout_records_uncertain_and_never_claims_failure() -> None:
    harness = await _harness()
    harness.adapter.raises_on_submit = True
    result = await harness.use_case.execute(harness.request)
    assert result.submitted is False
    assert result.status is ApplicationStatus.SUBMISSION_UNCERTAIN
    assert harness.adapter.submit_calls == 1
    assert (await harness.row())["status"] == "SUBMISSION_UNCERTAIN"


async def test_a_missing_session_still_records_the_error() -> None:
    """No browser to photograph; the reason must still reach the row."""
    harness = await _harness(with_run=False)

    with pytest.raises(PermanentError):
        await harness.use_case.execute(harness.request)

    row = await harness.row()
    assert row["status"] == "FAILED"
    assert "browser session is not open" in row["failure_evidence"]["error"]


async def test_a_failed_checklist_is_recorded_and_fails() -> None:
    """An unresolved warning is a submission failure, not a shrug."""
    harness = await _harness(plan=_plan(warnings=("an answer needs the candidate's eye",)))

    with pytest.raises(PermanentError) as exc:
        await harness.use_case.execute(harness.request)

    assert "checklist failed" in str(exc.value)
    row = await harness.row()
    assert row["status"] == "FAILED"
    assert row["failure_evidence"]["screenshot"] == FAILURE_SHOT
    assert "needs the candidate" in row["error"]


async def test_a_refused_checklist_is_reported_with_its_failures() -> None:
    harness = await _harness(plan=_plan(warnings=("an answer needs the candidate's eye",)))

    with pytest.raises(PermanentError) as exc:
        await harness.use_case.execute(harness.request)

    codes = [failure["code"] for failure in exc.value.details["failures"]]
    assert codes == ["unresolved_warning"]
    assert harness.adapter.submit_calls == 0


# ---------------------------------------------------------------------------
# The gates
# ---------------------------------------------------------------------------


async def test_a_missing_approval_pauses_and_records_no_failure() -> None:
    """The human has not acted yet: nothing failed, nothing is persisted."""
    harness = await _harness(with_approval=False)

    with pytest.raises(NeedsUserActionError):
        await harness.use_case.execute(harness.request)

    row = await harness.row()
    assert row["status"] == "READY_FOR_REVIEW"
    assert row.get("failure_evidence") is None
    assert harness.repository.failure_writes == []


async def test_prepare_only_never_reaches_the_vendor() -> None:
    harness = await _harness(mode=OperationMode.PREPARE_ONLY)

    with pytest.raises(PermanentError) as exc:
        await harness.use_case.execute(harness.request)

    assert "PREPARE_ONLY" in str(exc.value)
    assert harness.adapter.submit_calls == 0
    assert await harness.status() is ApplicationStatus.READY_FOR_REVIEW


async def test_an_application_in_a_state_that_cannot_submit_is_refused() -> None:
    harness = await _harness(status=ApplicationStatus.PREPARING)

    with pytest.raises(PermanentError) as exc:
        await harness.use_case.execute(harness.request)

    assert "not awaiting submission" in str(exc.value)
    assert harness.adapter.submit_calls == 0


async def test_the_status_change_is_published_once_per_transition() -> None:
    harness = await _harness()

    await harness.use_case.execute(harness.request)

    assert harness.bus.names() == ["user_approved", "submission_confirmed"]
    assert all(event.name == "application.status_changed" for event in harness.bus.published)
