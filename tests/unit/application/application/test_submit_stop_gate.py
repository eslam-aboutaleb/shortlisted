"""The stop gate in the submission controller (spec §30, §43).

The one thing this file exists to pin down is that the gate is asked *live*,
at the last moment, in front of the click. A submission request carries the
candidate's approval, and that approval was given against a system that may
have been stopped since - by an operator's `touch` or by the candidate's own
toggle minutes later. The approval is not evidence that the system is still
running, so `execute` asks the question again immediately before
`_submit_once`:

* a STOP file that appears after the request was approved still refuses the
  submission, with `rule="system_stopped"`, and leaves the row untouched, the
  approval un-transitioned and the vendor un-contacted;
* the same request, on a running system, still submits - the gate is a stop,
  not a new reason to refuse;
* an application that is already `SUBMITTED` answers `duplicate` even while
  stopped, because that is a fact about the vendor's database rather than a
  decision this system gets to make again.

Doubles are the in-memory repository and hand-written collaborators, as in
`test_submission_controller.py`: no browser, no network, no database.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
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
    ApprovalDecision,
    SubmissionRequest,
    SubmitApplicationUseCase,
)
from app.application.system.stop_policy import STOP_RULE, StopPolicy
from app.domain.application.state_machine import ApplicationEvent, next_status
from app.domain.application_answer.classification import QuestionCategory
from app.domain.common.clock import FrozenClock
from app.domain.common.errors import BlockedError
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

CANDIDATE = CandidateId("candidate-submission-stop")
JOB_ID = JobId("11111111-1111-5111-8111-111111111111")
APPLICATION_ID = ApplicationId("22222222-2222-5222-8222-222222222222")
RESUME_ID = ResumeId("resume-1")
SESSION_ID = SessionId("session-1")
SUBMISSION_TOKEN = "token-abc"
APPLY_URL = "https://apply.example.test/apply/42"
CONFIRMATION_URL = "https://apply.example.test/apply/42/submitted"
CONFIRMATION_TEXT = "Application received"
DOM = "<html><body><form>apply</form></body></html>"
NOW = datetime(2026, 3, 1, 9, 30, tzinfo=UTC)


# ---------------------------------------------------------------------------
# Doubles
# ---------------------------------------------------------------------------


class RecordingRepository:
    """The in-memory repository, plus a record of its atomic writes."""

    def __init__(self, session: MemorySession) -> None:
        self._inner = InMemoryApplicationRepository(session)
        self._session = session
        self.cas_calls: list[
            tuple[str, ApplicationStatus, str, Mapping[str, Any] | None]
        ] = []
        self.cas_wins = True

    async def get_by_id(
        self, application_id: ApplicationId
    ) -> ApplicationRecord | None:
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
        await self._inner.record_failure_evidence(
            application_id, evidence=evidence, error=error
        )


class RecordingStateMachine:
    """Asks the real transition table, and remembers what it applied."""

    def __init__(self, repository: RecordingRepository) -> None:
        self._repository = repository
        self.applied: list[Event] = []

    async def transition(
        self, application_id: ApplicationId, event: Event
    ) -> ApplicationStatus:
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


class FakeAdapter:
    """Records every submit it is asked to make, and makes none."""

    def __init__(self) -> None:
        self.submit_calls = 0

    async def submit(self, page: Any) -> bool:
        self.submit_calls += 1
        return True

    async def detect_submission(self, page: Any) -> bool:
        return True

    async def confirmation_text(self, page: Any) -> str:
        return CONFIRMATION_TEXT


class FakeSession:
    async def capture_state(self, *, label: str) -> str:
        return "storage://screenshots/placeholder.png"


class FakeDriver:
    """Carries the vendor's page: the click is made through the run."""

    session_id = SESSION_ID

    def __init__(self) -> None:
        self.page = FakePage()

    @property
    def is_attached(self) -> bool:
        return True


class FakePage:
    def __init__(self, url: str = CONFIRMATION_URL) -> None:
        self.url = url

    async def content(self) -> str:
        return DOM


# ---------------------------------------------------------------------------
# The harness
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


def _plan() -> ApplicationPlan:
    return ApplicationPlan(
        job_id=JOB_ID,
        application_id=APPLICATION_ID,
        mode=OperationMode.REVIEW_AND_SUBMIT,
        resume_id=RESUME_ID,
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
    request: SubmissionRequest
    session: MemorySession

    async def row(self) -> dict[str, Any]:
        for row in self.session.committed_rows("applications"):
            if str(row["id"]) == str(APPLICATION_ID):
                return row
        raise AssertionError("the application row is gone")

    async def status(self) -> ApplicationStatus:
        return ApplicationStatus((await self.row())["status"])


async def _harness(
    *,
    status: ApplicationStatus = ApplicationStatus.READY_FOR_REVIEW,
    stop: StopPolicy | None = None,
) -> Harness:
    session = MemorySession()
    repository = RecordingRepository(session)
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
    await session.commit()
    machine = RecordingStateMachine(repository)
    bus = RecordingEventBus()
    clock = FrozenClock(NOW)
    adapter = FakeAdapter()
    outcome = FillOutcome(
        application_id=APPLICATION_ID,
        candidate_id=CANDIDATE,
        job_id=JOB_ID,
        status=ApplicationStatus.READY_FOR_REVIEW,
        mode=OperationMode.REVIEW_AND_SUBMIT,
        plan=_plan(),
        checkpoint=_checkpoint(),
        attachments=(RESUME_ID,),
    )
    run = StartedRun(
        session=FakeSession(),  # type: ignore[arg-type]
        driver=FakeDriver(),  # type: ignore[arg-type]
        adapter=adapter,
        checkpoint=_checkpoint(),
        form=ApplicationForm(is_final_step=True),
        plan=_plan(),
    )
    request = SubmissionRequest(
        authorize=allow_fixture_submission,
        application_id=APPLICATION_ID,
        candidate_id=CANDIDATE,
        job_id=JOB_ID,
        mode=OperationMode.REVIEW_AND_SUBMIT,
        job=_job(),
        outcome=outcome,
        run=run,
        approval=ApprovalDecision(approved=True),
        resume_id=RESUME_ID,
    )
    use_case = SubmitApplicationUseCase(
        check_policy=allow_fixture_submission,
        repository=repository,
        state_machine=machine,
        events=bus,
        clock=clock,
        stop=stop,
    )
    return Harness(
        use_case=use_case,
        repository=repository,
        machine=machine,
        bus=bus,
        adapter=adapter,
        request=request,
        session=session,
    )


async def _stop_policy(tmp_path: Path) -> StopPolicy:
    return StopPolicy(
        stop_file=str(tmp_path / "STOP"),
        stop_state_file=str(tmp_path / "state" / "stop.json"),
    )


# ---------------------------------------------------------------------------
# The gate, on a stopped system
# ---------------------------------------------------------------------------


async def test_a_stopped_system_refuses_the_submission_with_its_rule(
    tmp_path: Path,
) -> None:
    """The rule is what the error middleware puts on the problem body."""
    harness = await _harness(stop=await _stop_policy(tmp_path))
    (tmp_path / "STOP").touch()

    with pytest.raises(BlockedError) as refused:
        await harness.use_case.execute(harness.request)

    assert refused.value.rule == STOP_RULE
    assert refused.value.details["trigger"] == "stop_file"


async def test_a_stopped_system_touches_neither_the_row_nor_the_vendor(
    tmp_path: Path,
) -> None:
    """A refused submission never reaches the vendor's submit control."""
    harness = await _harness(stop=await _stop_policy(tmp_path))
    (tmp_path / "STOP").touch()

    with pytest.raises(BlockedError):
        await harness.use_case.execute(harness.request)

    assert harness.adapter.submit_calls == 0, "the vendor's control was never clicked"
    assert harness.repository.cas_calls == [], "the submission token was never spent"
    assert harness.machine.applied == [], "the approval was never even transitioned"
    assert await harness.status() is ApplicationStatus.READY_FOR_REVIEW


async def test_a_stop_refusal_is_published_even_though_nothing_was_sent(
    tmp_path: Path,
) -> None:
    """The audit line for a thing that did not happen."""
    harness = await _harness(stop=await _stop_policy(tmp_path))
    (tmp_path / "STOP").touch()

    with pytest.raises(BlockedError):
        await harness.use_case.execute(harness.request)

    stopped = [
        event for event in harness.bus.published if event.name == "system.stopped"
    ]
    assert len(stopped) == 1
    assert stopped[0].payload == {"trigger": "stop_file"}
    assert stopped[0].candidate_id == CANDIDATE
    # The use case refused before the mode/approval bookkeeping began, so the
    # refusal event is the only event on the bus at all.
    assert [event.name for event in harness.bus.published] == ["system.stopped"]


async def test_a_stop_that_lands_after_the_approval_still_refuses_the_submission(
    tmp_path: Path,
) -> None:
    """The freshness property: the approval is not evidence of running.

    The request below was built, approved and is being submitted *now*; the
    switch was thrown after the human approved. A gate that trusted the
    request's own approval would click.
    """
    stop = await _stop_policy(tmp_path)
    harness = await _harness(stop=stop)
    assert stop.is_stopped(CANDIDATE) is None, "the system is running when approved"

    (tmp_path / "STOP").touch()  # ...and the operator stops it a moment later

    with pytest.raises(BlockedError):
        await harness.use_case.execute(harness.request)
    assert harness.adapter.submit_calls == 0


async def test_an_application_the_vendor_already_has_answers_as_a_duplicate(
    tmp_path: Path,
) -> None:
    """A stop is not a reason to doubt a fact about the vendor's database.

    The row says `SUBMITTED`; that is a statement about the vendor, not a
    decision this system is being asked to make now, so the stop gate does
    not turn it into a refusal.
    """
    harness = await _harness(
        status=ApplicationStatus.SUBMITTED, stop=await _stop_policy(tmp_path)
    )
    (tmp_path / "STOP").touch()

    outcome = await harness.use_case.execute(harness.request)

    assert outcome.duplicate is True
    assert outcome.submitted is True


# ---------------------------------------------------------------------------
# The gate, on a running system
# ---------------------------------------------------------------------------


async def test_a_running_system_still_submits(tmp_path: Path) -> None:
    """The gate is a stop, not a new reason to refuse."""
    harness = await _harness(stop=await _stop_policy(tmp_path))

    outcome = await harness.use_case.execute(harness.request)

    assert outcome.submitted is True
    assert outcome.duplicate is False
    assert await harness.status() is ApplicationStatus.SUBMITTED
    assert harness.adapter.submit_calls == 1


async def test_the_gate_is_wired_even_when_no_policy_is_injected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A caller that wires no policy still gets the configured one.

    This is what keeps the gate un-omittable: the API constructs the use
    case with the bus and the clock, and the stop still applies, because the
    default reads the process settings rather than nothing at all.
    """
    harness = await _harness(stop=None)
    from app.config.settings import Settings, SystemSettings, get_settings

    configured = Settings(
        system=SystemSettings(
            stop_file=str(tmp_path / "STOP"),
            stop_state_file=str(tmp_path / "state" / "stop.json"),
        )
    )
    monkeypatch.setattr(
        "app.application.application.submit.get_settings", lambda: configured
    )
    get_settings.cache_clear()
    (tmp_path / "STOP").touch()

    with pytest.raises(BlockedError) as refused:
        await harness.use_case.execute(harness.request)

    assert refused.value.rule == STOP_RULE
    assert harness.adapter.submit_calls == 0
