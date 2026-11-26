"""AUTOPILOT: the standing opt-in submits inside its bounds and nowhere else.

The mode was designed so the click's human is replaced by re-checkable
rules, and these tests pin each rule to its observable effect:

* off is off. An autopilot submit against a disabled policy is refused
  before the adapter is touched, and the refusal is receipted with its
  reason - "the system decided not to" always says why;
* the cap is counted from receipts, so an attempt that never confirmed
  spends nothing and the counter cannot drift from the history;
* a dry run fills, passes every check a live run passes, and stops:
  the vendor sees nothing, the row stays at review, and the only thing
  written is the receipt;
* truthfulness is not part of the opt-in: a required salary question
  with no honest answer stops an autopilot submit exactly the way it
  stops a human-driven one;
* a live autopilot submit needs no fresh approval and no per-click
  authorization callback, because the standing opt-in, the stop gate
  and the cap check are the authorization.

They run against the in-memory repository and the real state machine
with fake browser doubles, like the rest of the submit suite.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from tests.fixtures.submission_policy import allow_fixture_submission

from app.application.application.autopilot import (
    AutopilotPolicy,
    assert_autopilot_allows_submission,
)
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
from app.application.application.submit import (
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

CANDIDATE = CandidateId("candidate-autopilot")
JOB_ID = JobId("77777777-7777-7777-8777-777777777777")
APPLICATION_ID = ApplicationId("88888888-8888-8888-8888-888888888888")
RESUME_ID = ResumeId("resume-autopilot")
SESSION_ID = SessionId("session-autopilot")
NOW = datetime(2026, 5, 4, 8, 0, tzinfo=UTC)
REVIEW_URL = "https://boards.example.test/jobs/7/review"


class InMemoryAutopilotLog:
    """The receipt store, kept in a list so the tests can read it back."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def record(
        self,
        *,
        candidate_id: CandidateId,
        event: str,
        dry_run: bool,
        at: datetime,
        application_id: ApplicationId | None = None,
        job_id: JobId | None = None,
        detail: dict[str, object] | None = None,
    ) -> None:
        self.rows.append(
            {
                "candidate_id": str(candidate_id),
                "application_id": str(application_id) if application_id else None,
                "job_id": str(job_id) if job_id else None,
                "event": event,
                "dry_run": dry_run,
                "detail": detail or {},
                "at": at,
            }
        )

    async def count_today(
        self, *, candidate_id: CandidateId, event: str, at: datetime
    ) -> int:
        start = at.replace(hour=0, minute=0, second=0, microsecond=0)
        return sum(
            1
            for row in self.rows
            if row["candidate_id"] == str(candidate_id)
            and row["event"] == event
            and start <= row["at"] < start + timedelta(days=1)
        )

    def events(self) -> list[str]:
        return [row["event"] for row in self.rows]


def _job() -> Job:
    return Job(
        id=JOB_ID,
        source="greenhouse",
        source_job_id="gh-9",
        title="Backend Engineer",
        company="Example Labs",
        company_normalized="example labs",
        description="Python services.",
        apply_url=REVIEW_URL,
    )


def _field(
    field_id: str = "first_name",
    label: str = "First name",
    answer: str | None = "Eslam",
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


def _plan(*fields: PlannedField) -> ApplicationPlan:
    return ApplicationPlan(
        job_id=JOB_ID,
        application_id=APPLICATION_ID,
        mode=OperationMode.AUTOPILOT,
        resume_id=RESUME_ID,
        fields=fields or (_field(),),
    )


@dataclass
class FakeAdapter:
    submit_calls: int = 0

    async def submit(self, page: Any) -> bool:
        self.submit_calls += 1
        return True

    async def detect_submission(self, page: Any) -> bool:
        return True

    async def confirmation_text(self, page: Any) -> str:
        return "We received your application."


@dataclass
class FakeSession:
    closed: int = 0

    async def close(self) -> None:
        self.closed += 1

    async def capture_state(self, *, label: str) -> str:
        return f"{label}-screenshot"


@dataclass
class _Driver:
    page: Any = field(default_factory=lambda: SimpleNamespace(url=REVIEW_URL))


class RecordingEventBus:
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


def _form() -> ApplicationForm:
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


async def _stored(repository: InMemoryApplicationRepository) -> ApplicationRecord:
    record = ApplicationRecord(
        id=APPLICATION_ID,
        candidate_id=CANDIDATE,
        job_id=JOB_ID,
        status=ApplicationStatus.READY_FOR_REVIEW,
        mode=OperationMode.AUTOPILOT,
        idempotency_key="idem-autopilot",
        attempt=1,
        submission_token="token-autopilot",
        created_at=NOW,
        updated_at=NOW,
    )
    await repository.create(record)
    return record


def _request(
    adapter: FakeAdapter, session: FakeSession, plan: ApplicationPlan
) -> SubmissionRequest:
    return SubmissionRequest(
        authorize=None,  # no per-click callback: the standing opt-in authorizes
        application_id=APPLICATION_ID,
        candidate_id=CANDIDATE,
        job_id=JOB_ID,
        mode=OperationMode.AUTOPILOT,
        job=_job(),
        outcome=FillOutcome(
            application_id=APPLICATION_ID,
            candidate_id=CANDIDATE,
            job_id=JOB_ID,
            status=ApplicationStatus.READY_FOR_REVIEW,
            mode=OperationMode.AUTOPILOT,
            plan=plan,
            checkpoint=_checkpoint(),
            attachments=(RESUME_ID,),
            fields_filled=("first_name",),
            steps_filled=("first step",),
        ),
        run=StartedRun(
            session=session,  # type: ignore[arg-type]
            driver=_Driver(),  # type: ignore[arg-type]
            adapter=adapter,  # type: ignore[arg-type]
            checkpoint=_checkpoint(),
            form=_form(),
            plan=plan,
        ),
        approval=None,  # no fresh decision: that is the point of the mode
        resume_id=RESUME_ID,
    )


async def _ready(
    *,
    policy: AutopilotPolicy,
    log: InMemoryAutopilotLog,
    fields: tuple[PlannedField, ...] = (),
) -> tuple[
    SubmitApplicationUseCase,
    FakeAdapter,
    FakeSession,
    SubmissionRequest,
    InMemoryApplicationRepository,
]:
    store = MemorySession()
    repository = InMemoryApplicationRepository(store)
    await _stored(repository)
    await store.commit()
    adapter = FakeAdapter()
    session = FakeSession()
    case = SubmitApplicationUseCase(
        check_policy=allow_fixture_submission,
        repository=repository,
        state_machine=ApplicationStateMachineAdapter(repository),
        events=RecordingEventBus(),
        clock=FrozenClock(NOW),
        autopilot=policy,
        autopilot_log=log,
    )
    return (
        case,
        adapter,
        session,
        _request(adapter, session, _plan(*fields)),
        repository,
    )


def _policy(
    *, enabled: bool = True, cap: int | None = None, dry_run: bool = False
) -> AutopilotPolicy:
    return AutopilotPolicy(enabled=enabled, daily_cap=cap, dry_run=dry_run)


async def test_a_disabled_policy_refuses_before_the_vendor_and_receipts_the_reason():
    log = InMemoryAutopilotLog()
    case, adapter, _session, request, repository = await _ready(
        policy=_policy(enabled=False), log=log
    )
    with pytest.raises(PermanentError, match="autopilot mode is not enabled"):
        await case.execute(request)
    assert adapter.submit_calls == 0
    assert log.events() == ["refused"]
    assert "not enabled" in log.rows[0]["detail"]["reason"]
    row = await repository.get_by_id(APPLICATION_ID)
    assert row is not None and row.status is ApplicationStatus.READY_FOR_REVIEW


async def test_the_cap_counts_only_confirmed_submissions_and_stops_at_the_limit():
    log = InMemoryAutopilotLog()
    for _ in range(3):
        await log.record(
            candidate_id=CANDIDATE,
            event="submitted",
            dry_run=False,
            at=NOW - timedelta(hours=1),
        )
    case, adapter, _session, request, repository = await _ready(
        policy=_policy(cap=3), log=log
    )
    with pytest.raises(PermanentError, match="daily submission cap"):
        await case.execute(request)
    assert adapter.submit_calls == 0
    assert log.events()[-1] == "refused"
    assert log.rows[-1]["detail"] == {"reason": log.rows[-1]["detail"]["reason"]}
    row = await repository.get_by_id(APPLICATION_ID)
    assert row is not None and row.status is ApplicationStatus.READY_FOR_REVIEW


async def test_a_refusal_and_a_dry_run_spend_nothing_from_the_cap():
    log = InMemoryAutopilotLog()
    await log.record(
        candidate_id=CANDIDATE,
        event="refused",
        dry_run=False,
        at=NOW - timedelta(hours=1),
    )
    await log.record(
        candidate_id=CANDIDATE,
        event="dry_run_completed",
        dry_run=True,
        at=NOW - timedelta(hours=1),
    )
    policy = _policy(cap=1)
    await assert_autopilot_allows_submission(
        policy=policy, log=log, candidate_id=CANDIDATE, at=NOW
    )


async def test_a_dry_run_passes_every_check_and_then_leaves_everything_untouched():
    log = InMemoryAutopilotLog()
    case, adapter, session, request, repository = await _ready(
        policy=_policy(dry_run=True), log=log
    )
    outcome = await case.execute(request)
    assert outcome.submitted is False
    assert outcome.status is ApplicationStatus.READY_FOR_REVIEW
    assert adapter.submit_calls == 0
    assert session.closed == 0
    assert log.events() == ["submit_attempted", "dry_run_completed"]
    assert all(row["dry_run"] for row in log.rows)
    row = await repository.get_by_id(APPLICATION_ID)
    assert row is not None and row.status is ApplicationStatus.READY_FOR_REVIEW


async def test_a_live_autopilot_submit_clicks_without_a_fresh_approval():
    log = InMemoryAutopilotLog()
    case, adapter, _session, request, _repository = await _ready(
        policy=_policy(), log=log
    )
    outcome = await case.execute(request)
    assert outcome.submitted is True
    assert outcome.status is ApplicationStatus.SUBMITTED
    assert adapter.submit_calls == 1
    assert log.events() == ["submit_attempted", "submitted"]
    receipt = log.rows[-1]
    assert receipt["dry_run"] is False
    assert receipt["application_id"] == str(APPLICATION_ID)
    assert "confirmation_url" in receipt["detail"]


async def test_truthfulness_is_not_opted_in_to_an_unanswerable_salary_stops_the_click():
    log = InMemoryAutopilotLog()
    case, adapter, _session, request, _repository = await _ready(
        policy=_policy(),
        log=log,
        fields=(
            _field(),
            _field(
                "desired_salary",
                "Desired salary",
                "",
                origin=FieldOrigin.GENERATED_FROM_CV_AND_JD,
                category=QuestionCategory.SALARY,
            ),
        ),
    )
    with pytest.raises(NeedsUserActionError):
        await case.execute(request)
    assert adapter.submit_calls == 0
    # The gate already counted the attempt; the truthfulness check is what stopped it.
    assert log.events() == ["submit_attempted"]


async def test_autopilot_without_its_audit_log_refuses_rather_than_submit_unaccountably():
    store = MemorySession()
    repository = InMemoryApplicationRepository(store)
    await _stored(repository)
    await store.commit()
    adapter = FakeAdapter()
    case = SubmitApplicationUseCase(
        check_policy=allow_fixture_submission,
        repository=repository,
        state_machine=ApplicationStateMachineAdapter(repository),
        events=RecordingEventBus(),
        clock=FrozenClock(NOW),
        autopilot=_policy(),
        autopilot_log=None,
    )
    with pytest.raises(PermanentError, match="audit log"):
        await case.execute(_request(adapter, FakeSession(), _plan()))
    assert adapter.submit_calls == 0


async def test_the_default_policy_is_uncapped():
    policy = _policy()
    assert policy.daily_cap is None
    log = InMemoryAutopilotLog()
    for _ in range(20):
        await log.record(
            candidate_id=CANDIDATE,
            event="submitted",
            dry_run=False,
            at=NOW - timedelta(hours=1),
        )
    await assert_autopilot_allows_submission(
        policy=policy, log=log, candidate_id=CANDIDATE, at=NOW
    )
