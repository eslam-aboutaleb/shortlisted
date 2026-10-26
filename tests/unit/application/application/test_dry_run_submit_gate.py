"""The dry run's stop, from the submit side (plan 30, spec §30, §43).

A dry run ends a run in `DRY_RUN_COMPLETED`, and the first question anyone
should ask of that is: can it still be submitted? The answer must not depend
on a check that has to be remembered in the right place - it has to be the
same one the ordinary review gate uses, so the two cannot drift apart.

These tests go at the guard itself, in the only vocabulary both layers read:
* the row's status, against `SUBMITTABLE_STATES`, with the mode gate passed
  on purpose so the status is what refuses - a mode that may submit, a status
  that may not;
* the outcome's own verdicts, `can_submit` and `is_at_review`, which is what
  the live run guards on;
* the click, counted. A refusal is only worth what it does not do.

The real vendor page is `tests/browser/test_application_flow.py` and the real
HTTP stack is `tests/integration/test_applications_api.py`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest
from tests.fixtures.submission_policy import allow_fixture_submission

from app.application.application.execute import (
    ExecutionRequest,
    FillOutcome,
    StartedRun,
)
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
from app.domain.application_answer.classification import QuestionCategory
from app.domain.common.clock import FrozenClock
from app.domain.common.errors import PermanentError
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
    ApplicationStatus,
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

CANDIDATE = CandidateId("candidate-dry-run")
JOB_ID = JobId("55555555-5555-5555-8555-555555555559")
APPLICATION_ID = ApplicationId("66666666-6666-6666-8666-666666666659")
RESUME_ID = ResumeId("resume-dry-run")
SESSION_ID = SessionId("session-dry-run")
NOW = datetime(2026, 5, 4, 8, 0, tzinfo=UTC)
REVIEW_URL = "https://boards.example.test/jobs/1/review"


@dataclass
class _Driver:
    """The page a submit is clicked through."""

    page: Any = field(default_factory=object)


@dataclass
class CountingAdapter:
    """An adapter that counts its clicks and its fills.

    A dry run must fill the form and never click the submit control, so the
    two counts are what "never clicks" means as a measurement: one is the
    work, the other is the thing that must not happen.
    """

    filled: list[str] = field(default_factory=list)
    submit_calls: int = 0

    async def fill_field(self, page: Any, field: ApplicationField, answer: str) -> None:
        self.filled.append(field.field_id)

    async def submit(self, page: Any) -> bool:
        self.submit_calls += 1
        return True

    async def detect_submission(self, page: Any) -> bool:
        return False

    async def confirmation_text(self, page: Any) -> str:
        raise AssertionError("a dry run has nothing to confirm")


class RecordingEventBus:
    """The event bus, recording the timeline the candidate's UI would show."""

    def __init__(self) -> None:
        self.published: list[DomainEvent] = []

    async def publish(self, event: DomainEvent) -> None:
        self.published.append(event)


def _job() -> Job:
    """A posting whose apply URL is the form's own host."""
    return Job(
        id=JOB_ID,
        source="greenhouse",
        source_job_id="gh-79",
        title="Senior Backend Engineer",
        company="Example Labs",
        company_normalized="example labs",
        description="Distributed systems in Python.",
        apply_url=REVIEW_URL,
    )


def _plan() -> ApplicationPlan:
    return ApplicationPlan(
        job_id=JOB_ID,
        application_id=APPLICATION_ID,
        mode=OperationMode.REVIEW_AND_SUBMIT,
        resume_id=RESUME_ID,
        warnings=(),
        fields=(
            PlannedField(
                field_id="full_name",
                label="Full name",
                kind=FieldKind.TEXT,
                required=True,
                category=QuestionCategory.PERSONAL,
                answer="Eslam",
                origin=FieldOrigin.PROFILE,
                confidence=0.95,
            ),
        ),
    )


def _form() -> ApplicationForm:
    return ApplicationForm(
        fields=(
            ApplicationField(
                field_id="full_name",
                label="Full name",
                kind=FieldKind.TEXT,
                required=True,
                input_type="text",
            ),
        ),
        submit_label="Submit application",
        has_file_input=False,
    )


def _checkpoint() -> ExecutionCheckpoint:
    return ExecutionCheckpoint(
        application_id=APPLICATION_ID,
        session_id=SESSION_ID,
        step_index=0,
        url=REVIEW_URL,
        phase=ExecutionPhase.AT_REVIEW,
        ats_name="recording",
        occurred_at=NOW,
        filled_field_ids=("full_name",),
    )


def _outcome(
    status: ApplicationStatus,
    adapter: CountingAdapter,
    *,
    dry_run: bool = True,
    screenshots: tuple[str, ...] = ("label-review-screenshot",),
) -> FillOutcome:
    return FillOutcome(
        application_id=APPLICATION_ID,
        candidate_id=CANDIDATE,
        job_id=JOB_ID,
        status=status,
        mode=OperationMode.REVIEW_AND_SUBMIT,
        plan=_plan(),
        checkpoint=_checkpoint(),
        fields_filled=("full_name",),
        steps_filled=("step 1",),
        screenshots=screenshots,
        dry_run=dry_run,
    )


def _run(adapter: CountingAdapter) -> StartedRun:
    return StartedRun(
        session=None,  # type: ignore[arg-type]
        driver=_Driver(),  # type: ignore[arg-type]
        adapter=adapter,  # type: ignore[arg-type]
        checkpoint=_checkpoint(),
        form=_form(),
        plan=_plan(),
    )


async def _stored(
    repository: InMemoryApplicationRepository, status: ApplicationStatus
) -> ApplicationRecord:
    """The row a finished run leaves behind, in the status it left it."""
    record = ApplicationRecord(
        id=APPLICATION_ID,
        candidate_id=CANDIDATE,
        job_id=JOB_ID,
        status=status,
        mode=OperationMode.REVIEW_AND_SUBMIT,
        idempotency_key="idem-dry-run",
        attempt=1,
        submission_token="token-dry-run",
        created_at=NOW,
        updated_at=NOW,
    )
    await repository.create(record)
    return record


def _request(
    adapter: CountingAdapter,
    outcome: FillOutcome,
    *,
    submit_guard: Any = None,
) -> SubmissionRequest:
    return SubmissionRequest(
        authorize=allow_fixture_submission,
        application_id=APPLICATION_ID,
        candidate_id=CANDIDATE,
        job_id=JOB_ID,
        mode=OperationMode.REVIEW_AND_SUBMIT,
        job=_job(),
        outcome=outcome,
        run=_run(adapter),
        approval=ApprovalDecision(approved=True),
        resume_id=RESUME_ID,
        submit_guard=submit_guard,
    )


# ---------------------------------------------------------------------------
# The row refuses, whatever the mode permits
# ---------------------------------------------------------------------------


async def test_submit_refuses_a_dry_run_row_and_never_clicks() -> None:
    """`REVIEW_AND_SUBMIT` may submit; `DRY_RUN_COMPLETED` may not be submitted.

    The mode gate is passed on purpose: a refusal that came from the mode
    would prove the mode ladder, not the dry run. What refuses here is the
    status allow-list every submit guard reads - the same one that keeps an
    application that has merely stopped short of review from being sent.
    """
    store = MemorySession()
    repository = InMemoryApplicationRepository(store)
    await _stored(repository, ApplicationStatus.DRY_RUN_COMPLETED)
    await store.commit()

    adapter = CountingAdapter()
    bus = RecordingEventBus()
    use_case = SubmitApplicationUseCase(
        check_policy=allow_fixture_submission,
        repository=repository,
        state_machine=ApplicationStateMachineAdapter(repository),
        events=bus,
        clock=FrozenClock(NOW),
    )
    registry = RunRegistry()

    with pytest.raises(PermanentError) as exc:
        await use_case.execute(
            _request(
                adapter,
                _outcome(ApplicationStatus.DRY_RUN_COMPLETED, adapter),
                submit_guard=registry.submit_guard(APPLICATION_ID),
            )
        )

    assert "not awaiting submission" in str(exc.value)
    assert exc.value.details["status"] == "DRY_RUN_COMPLETED"
    # The refusal is worth exactly nothing if the click happened on the way
    # out, and a dry run's whole claim is that it did not.
    assert adapter.submit_calls == 0
    assert bus.published == []


async def test_a_dry_run_outcome_does_not_offer_a_submit() -> None:
    """The outcome's own verdict: not at review, so not submittable.

    `FillOutcome.can_submit` is what the live run guards on
    (`_refuse_unless_the_run_may_submit`), and a run that reached a dry-run
    stop is neither at the review page nor in a mode-eligible state, however
    many screenshots it captured on the way.
    """
    outcome = _outcome(ApplicationStatus.DRY_RUN_COMPLETED, CountingAdapter())

    assert outcome.can_submit is False
    assert outcome.is_at_review is False
    assert outcome.dry_run is True


async def test_an_ordinary_review_outcome_still_offers_a_submit() -> None:
    """The same verdicts from `READY_FOR_REVIEW`, so the test discriminates.

    Without this the assertion above would pass for a flag that refused every
    outcome. The screenshot is the dry run's, and the review run's answer is
    the one that has to stay affirmative.
    """
    outcome = _outcome(
        ApplicationStatus.READY_FOR_REVIEW,
        CountingAdapter(),
        dry_run=False,
    )

    assert outcome.can_submit is True
    assert outcome.is_at_review is True
    assert outcome.dry_run is False


# ---------------------------------------------------------------------------
# The request
# ---------------------------------------------------------------------------


def test_a_dry_run_is_opt_in_on_the_request() -> None:
    """`dry_run` defaults to false: a caller that says nothing is unchanged.

    Every existing caller - the worker, the batch runner, the resume - builds
    an `ExecutionRequest` without the flag, and the engine must treat that as
    the run it always ran. The default is read off the field rather than off
    a constructed request, so "unchanged" is a statement about the dataclass
    and not about one call site.
    """
    assert ExecutionRequest.__dataclass_fields__["dry_run"].default is False
    request = ExecutionRequest(
        application_id=APPLICATION_ID,
        candidate_id=CANDIDATE,
        job_id=JOB_ID,
        session_id=SESSION_ID,
        job=_job(),
        url=REVIEW_URL,
        mode=OperationMode.REVIEW_AND_SUBMIT,
    )

    assert request.dry_run is False
    assert (
        ExecutionRequest(
            application_id=APPLICATION_ID,
            candidate_id=CANDIDATE,
            job_id=JOB_ID,
            session_id=SESSION_ID,
            job=_job(),
            url=REVIEW_URL,
            mode=OperationMode.REVIEW_AND_SUBMIT,
            dry_run=True,
        ).dry_run
        is True
    )
