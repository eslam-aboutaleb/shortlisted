"""The submission controller (spec §30, §44, §45, §53, §54).

Filling a form is preparation; submission is the one irreversible
act in the whole system, so it is separated from the engine that
fills and gated three times over:

* **The mode ladder.** Only `REVIEW_AND_SUBMIT` may submit, and the
  gate is the state machine's own allow-list - the same authority
  the planner and the engine consult, so the three cannot disagree.
* **The checklist.** Every item of spec §53 is re-derived from the
  plan's own data - origins, required flags, warnings - rather than
  trusted from a flag somebody set earlier. A checklist that reads
  the data it guards cannot be satisfied by a stale claim.
* **The human.** No approval event, no submission. The decision is
  data the API carries, and the EEO/LEGAL disposition is part of
  it, because "the model handled the demographic questions" is not
  a decision a human ever made.

The final status change is the one transition that does not go
through `ApplicationStateMachine.transition()`: it goes through the
repository's compare-and-set on the submission token, because that
is the only place the token can be checked atomically with the
write. Every other transition - approval, uncertainty, failure -
goes through the machine, and the machine's table is what makes a
second submit after `SUBMITTED` illegal rather than merely unlikely.

Approval is idempotent with respect to the persisted status. A
process that dies between the `SUBMITTING` commit and the vendor's
submit control leaves a row the table has no `USER_APPROVED` edge
out of; re-applying the approval there would raise outside the
failure handler and strand the application in a state `SUBMITTABLE_STATES`
says it may still submit from. So the approval is applied only when the
row has not been approved yet, and the machine stays the sole writer
of every status that is applied.

Failure is recorded, not raised and forgotten: a failed submission
lands in `FAILED` with a screenshot, the DOM and the error on the row
itself, so the candidate can see what they sent and what the vendor
said back (spec §44).
"""

from __future__ import annotations

import contextlib
from collections.abc import Coroutine
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Final
from urllib.parse import urlparse

from app.application.application.execute import (
    APPLICATION_STATUS_CHANGED,
    FillOutcome,
    StartedRun,
)
from app.application.application.planner import FieldOrigin, PlannedField
from app.domain.application.state_machine import (
    SUBMITTABLE_STATES,
    ApplicationEvent,
    assert_mode_allows_submission,
    next_status,
)
from app.domain.application_answer.classification import QuestionCategory
from app.domain.common.clock import Clock
from app.domain.common.errors import NeedsUserActionError, PermanentError
from app.domain.common.ids import ApplicationId, CandidateId, JobId, ResumeId
from app.domain.job.job import Job
from app.domain.ports import (
    ApplicationRecord,
    ApplicationRepository,
    ApplicationStateMachine,
    ApplicationStatus,
    DomainEvent,
    Event,
    EventBus,
    FieldKind,
    OperationMode,
)

#: The dispositions a human can take on the EEO/LEGAL block.
#:
#: Two, no third: either the human approved the block, or the form
#: asked nothing and the human skipped it. "The system decided" is
#: not a disposition, which is why it is not a member.
APPROVED: Final[str] = "approved"
SKIPPED: Final[str] = "skipped"
_EEO_DISPOSITIONS: Final[frozenset[str]] = frozenset({APPROVED, SKIPPED})

#: Fields whose answer is the candidate's own to give, by category.
_PROTECTED_CATEGORIES: Final[frozenset[QuestionCategory]] = frozenset(
    {QuestionCategory.SALARY, QuestionCategory.EEO, QuestionCategory.LEGAL}
)


class ApprovalDecision:
    """The human's explicit decision to submit (spec §30).

    `approved` is the decision itself. `eeo_legal` records what the
    human did with the EEO/LEGAL block - approved it, or skipped it
    because the form asked nothing - so an audit trail can show the
    human saw the block rather than infer it from a checkbox state.
    """

    __slots__ = ("approved", "eeo_legal", "notes")

    def __init__(
        self,
        *,
        approved: bool,
        eeo_legal: str = SKIPPED,
        notes: str = "",
    ) -> None:
        if eeo_legal not in _EEO_DISPOSITIONS:
            raise PermanentError(
                "the EEO/LEGAL disposition must be approved or skipped",
                details={"eeo_legal": eeo_legal},
            )
        self.approved = approved
        self.eeo_legal = eeo_legal
        self.notes = notes

    def __repr__(self) -> str:
        return f"ApprovalDecision(approved={self.approved!r}, eeo_legal={self.eeo_legal!r})"


@dataclass(frozen=True, slots=True)
class ChecklistFailure:
    """One reason the pre-submission checklist refused."""

    code: str
    detail: str
    field_id: str | None = None


@dataclass(frozen=True, slots=True)
class Confirmation:
    """The evidence a submission was received (spec §54).

    A submission without these four artefacts is not a submission
    the system may call successful: the URL the vendor landed on,
    when it was captured, what the vendor said, and the screenshot
    of the page that said it.
    """

    url: str
    captured_at: datetime
    text: str
    screenshot: str

    def as_payload(self) -> dict[str, Any]:
        """The evidence as it is persisted with the status change."""
        return {
            "url": self.url,
            "captured_at": self.captured_at.isoformat(),
            "text": self.text,
            "screenshot": self.screenshot,
        }


@dataclass(frozen=True, slots=True)
class SubmissionRequest:
    """Everything a submission needs, and nothing it may invent.

    `outcome` is the filled run's outcome - it carries the merged
    plan, the attachments and the screenshots - and `run` is the
    live session the submit control is clicked through. A request
    without a run cannot submit, because the form is on a screen
    somewhere, not in a database.
    """

    application_id: ApplicationId
    candidate_id: CandidateId
    job_id: JobId
    mode: OperationMode
    job: Job
    outcome: FillOutcome
    run: StartedRun | None = None
    approval: ApprovalDecision | None = None
    resume_id: ResumeId | None = None
    trace_id: str | None = None


@dataclass(frozen=True, slots=True)
class SubmissionOutcome:
    """What a submission produced.

    A failure is not one of these: it is persisted on the application
    row - the screenshot, the DOM, the error - and re-raised, because a
    failure the caller has to be told about by an exception is a failure
    the review screen must not have to guess at.
    """

    application_id: ApplicationId
    candidate_id: CandidateId
    job_id: JobId
    status: ApplicationStatus
    submitted: bool
    duplicate: bool = False
    confirmation: Confirmation | None = None
    events: tuple[DomainEvent, ...] = ()


class SubmitApplicationUseCase:
    """Submit a reviewed application, once, with proof.

    The order is the contract: mode gate, the row's own status,
    human decision, checklist, idempotent approval, click,
    confirmation, compare-and-set. Each stage refuses before the next
    one does any work, so a refused submission never touches a
    vendor's form.
    """

    def __init__(
        self,
        *,
        repository: ApplicationRepository,
        state_machine: ApplicationStateMachine,
        events: EventBus,
        clock: Clock,
    ) -> None:
        self._repository = repository
        self._machine = state_machine
        self._events = events
        self._clock = clock

    async def execute(self, request: SubmissionRequest) -> SubmissionOutcome:
        """Submit the application the request names, or refuse it."""
        assert_mode_allows_submission(request.mode)
        record = await self._repository.get_by_id(request.application_id)
        if record is None:
            raise PermanentError(
                "the application does not exist",
                details={"application_id": str(request.application_id)},
            )
        if record.status is ApplicationStatus.SUBMITTED:
            return SubmissionOutcome(
                application_id=request.application_id,
                candidate_id=request.candidate_id,
                job_id=request.job_id,
                status=ApplicationStatus.SUBMITTED,
                submitted=True,
                duplicate=True,
            )
        if record.status not in SUBMITTABLE_STATES:
            raise PermanentError(
                "the application is not awaiting submission",
                details={
                    "application_id": str(request.application_id),
                    "status": record.status.value,
                },
            )
        try:
            approval = self._approval(request)
            failures = self._checklist(request)
            if failures:
                raise PermanentError(
                    f"the pre-submission checklist failed: {_named(failures)}",
                    details={"failures": [asdict(failure) for failure in failures]},
                )
        except NeedsUserActionError:
            raise
        except Exception as error:
            await self._record_failure(request, error, record.status, [])
            raise

        events: list[DomainEvent] = []
        # Annotated, not inferred: the `SUBMITTABLE_STATES` membership test
        # above narrows `status` to the literal members of that set, and the
        # approval transition returns any status at all.
        status: ApplicationStatus = record.status
        # Outside the failure handler on purpose: if the machine refuses the
        # approval it is because the row moved underneath us, and recording a
        # failure then would put failure evidence on a row that may already
        # be `SUBMITTED`. The retry of a crashed submit is handled here, not
        # by the table: `SUBMITTING` has no `USER_APPROVED` edge, so the
        # approval is applied only when it has not been applied yet.
        if status is ApplicationStatus.READY_FOR_REVIEW:
            status = await self._transition(request, status, ApplicationEvent.USER_APPROVED, events)
        try:
            return await self._submit(request, record, status, approval, events)
        except Exception as error:
            await self._record_failure(request, error, status, events)
            raise PermanentError(
                f"submission failed: {error}",
                details={"application_id": str(request.application_id)},
            ) from error

    # -- the checklist ---------------------------------------------------

    def _approval(self, request: SubmissionRequest) -> ApprovalDecision:
        """The human's decision, or a refusal that names what is missing."""
        approval = request.approval
        if approval is None or not approval.approved:
            raise NeedsUserActionError(
                "submission needs an explicit approval from the candidate",
                prompt="Review the application, then approve submission.",
                details={"application_id": str(request.application_id)},
            )
        return approval

    def _checklist(self, request: SubmissionRequest) -> tuple[ChecklistFailure, ...]:
        """Spec §53, re-derived from the plan's own data.

        Every check reads the plan the review screen showed, so the
        checklist cannot pass on a plan the candidate never saw.
        """
        plan = request.outcome.plan
        failures: list[ChecklistFailure] = []
        if plan.job_id != request.job_id or request.job.id != request.job_id:
            failures.append(
                ChecklistFailure(
                    code="wrong_job",
                    detail=(
                        f"the plan is for job {plan.job_id}, not the requested job {request.job_id}"
                    ),
                )
            )
        company = plan.field("company")
        if (
            company is not None
            and company.is_answered
            and company.answer.strip().lower() != request.job.company_normalized
        ):
            failures.append(
                ChecklistFailure(
                    code="wrong_company",
                    detail=(f"the form names {company.answer!r}, not {request.job.company!r}"),
                    field_id=company.field_id,
                )
            )
        self._check_destination(request, failures)
        self._check_attachments(request, failures)
        for planned in plan.required_unanswered:
            failures.append(
                ChecklistFailure(
                    code="required_unanswered",
                    detail=f"{planned.label} is required and has no answer",
                    field_id=planned.field_id,
                )
            )
        for warning in plan.warnings:
            failures.append(ChecklistFailure(code="unresolved_warning", detail=warning))
        for planned in plan.fields:
            self._check_field(planned, failures)
        return tuple(failures)

    def _check_destination(
        self, request: SubmissionRequest, failures: list[ChecklistFailure]
    ) -> None:
        """The form must be on the posting's own domain.

        A posting with no apply URL has no domain to check; a run
        with no checkpoint URL has not navigated anywhere yet.
        """
        apply_url = request.job.apply_url or ""
        filled_url = request.outcome.checkpoint.url
        if not apply_url or not filled_url:
            return
        if urlparse(apply_url).hostname != urlparse(filled_url).hostname:
            failures.append(
                ChecklistFailure(
                    code="wrong_destination",
                    detail=(
                        f"the form is on {urlparse(filled_url).hostname!r}, "
                        f"not the posting's {urlparse(apply_url).hostname!r}"
                    ),
                )
            )

    def _check_attachments(
        self, request: SubmissionRequest, failures: list[ChecklistFailure]
    ) -> None:
        """Exactly the planned resume is attached - no more, no less."""
        attachments = request.outcome.attachments
        planned = request.outcome.plan.resume_id
        if planned is None:
            if attachments:
                failures.append(
                    ChecklistFailure(
                        code="unexpected_attachment",
                        detail=(
                            "the plan selected no resume, but "
                            f"{', '.join(str(resume_id) for resume_id in attachments)} "
                            "was attached"
                        ),
                    )
                )
            return
        if attachments != (planned,):
            failures.append(
                ChecklistFailure(
                    code="wrong_attachment",
                    detail=(
                        f"the plan selected {planned}, "
                        f"but {', '.join(str(resume_id) for resume_id in attachments)} "
                        "was attached"
                    ),
                )
            )
        if request.resume_id is not None and request.resume_id != planned:
            failures.append(
                ChecklistFailure(
                    code="reviewed_resume_mismatch",
                    detail=(
                        f"the candidate reviewed {request.resume_id}, "
                        f"but the plan selected {planned}"
                    ),
                )
            )

    def _check_field(self, planned: PlannedField, failures: list[ChecklistFailure]) -> None:
        """One field's provenance against the categories the human owns.

        Salary, EEO and LEGAL answers are the candidate's to give, so
        a planned value from any other origin is refused - the system
        never states a salary expectation and never answers a
        demographic question on the candidate's behalf. A checkbox
        that is checked must have been checked by the candidate too:
        an unchecked box sends nothing, a checked one sends a claim.
        """
        if not planned.is_answered:
            return
        if (
            planned.category in _PROTECTED_CATEGORIES or _mentions_salary(planned)
        ) and planned.origin is not FieldOrigin.USER_PROVIDED:
            failures.append(
                ChecklistFailure(
                    code="answer_not_user_provided",
                    detail=(
                        f"{planned.label} is the candidate's own to answer, "
                        f"but the plan filled it from {planned.origin.value}"
                    ),
                    field_id=planned.field_id,
                )
            )
        if planned.kind is FieldKind.CHECKBOX and planned.origin is not FieldOrigin.USER_PROVIDED:
            failures.append(
                ChecklistFailure(
                    code="checkbox_not_user_provided",
                    detail=(
                        f"{planned.label} was checked from {planned.origin.value}; "
                        "only the candidate may check a box"
                    ),
                    field_id=planned.field_id,
                )
            )

    # -- the submission --------------------------------------------------

    async def _submit(
        self,
        request: SubmissionRequest,
        record: ApplicationRecord,
        status: ApplicationStatus,
        approval: ApprovalDecision,
        events: list[DomainEvent],
    ) -> SubmissionOutcome:
        """Click submit, verify the confirmation, and record it."""
        run = request.run
        if run is None:
            raise PermanentError(
                "the application's browser session is not open",
                details={"application_id": str(request.application_id)},
            )
        page = run.driver.page
        if not await run.adapter.submit(page):
            raise PermanentError(
                "the review page offered no submit control",
                details={"application_id": str(request.application_id)},
            )
        if not await run.adapter.detect_submission(page):
            uncertain = await self._transition(
                request,
                status,
                ApplicationEvent.SUBMISSION_UNVERIFIED,
                events,
            )
            return SubmissionOutcome(
                application_id=request.application_id,
                candidate_id=request.candidate_id,
                job_id=request.job_id,
                status=uncertain,
                submitted=False,
                events=tuple(events),
            )
        confirmation = await self._confirmation(run)
        won = await self._repository.compare_and_set_submitted(
            request.application_id,
            expected_status=ApplicationStatus.SUBMITTING,
            submission_token=record.submission_token,
            confirmation=self._persisted_evidence(confirmation, approval),
        )
        if not won:
            return SubmissionOutcome(
                application_id=request.application_id,
                candidate_id=request.candidate_id,
                job_id=request.job_id,
                status=ApplicationStatus.SUBMITTED,
                submitted=True,
                duplicate=True,
                confirmation=confirmation,
                events=tuple(events),
            )
        events.append(
            self._status_event(
                request,
                ApplicationEvent.SUBMISSION_CONFIRMED,
                ApplicationStatus.SUBMITTING,
                ApplicationStatus.SUBMITTED,
            )
        )
        await self._publish(events[-1])
        return SubmissionOutcome(
            application_id=request.application_id,
            candidate_id=request.candidate_id,
            job_id=request.job_id,
            status=ApplicationStatus.SUBMITTED,
            submitted=True,
            confirmation=confirmation,
            events=tuple(events),
        )

    async def _confirmation(self, run: StartedRun) -> Confirmation:
        """Capture the four artefacts that prove a submission."""
        page = run.driver.page
        return Confirmation(
            url=str(getattr(page, "url", "") or ""),
            captured_at=self._clock.now(),
            text=await run.adapter.confirmation_text(page),
            screenshot=await run.session.capture_state(label="confirmation"),
        )

    def _persisted_evidence(
        self, confirmation: Confirmation, approval: ApprovalDecision
    ) -> dict[str, Any]:
        """The confirmation, carrying the human's EEO/LEGAL disposition.

        §53 makes the disposition part of the decision, and the audit
        trail has to show the candidate saw the block rather than infer
        it from a checkbox state. The compare-and-set is already writing
        the confirmed submission's evidence in one statement, so the
        disposition rides with it: durable, atomic with the status
        change, and no second store to keep in step. An event would not
        do: events are not the record an auditor reads back.
        """
        return {
            **confirmation.as_payload(),
            "approval": {
                "approved": approval.approved,
                "eeo_legal": approval.eeo_legal,
                "notes": approval.notes,
            },
        }

    async def _failure_evidence(self, request: SubmissionRequest, message: str) -> dict[str, Any]:
        """Screenshot, DOM and error, so a failure can be replayed (spec §44).

        Candidate data: this is what goes to the row and to encrypted
        storage, never to a log line. Every artefact is best-effort, so
        a screenshot that cannot be taken costs the screenshot and
        nothing else - the reason the submission failed is always
        recorded.
        """
        evidence: dict[str, Any] = {
            "error": message,
            "failed_at": self._clock.now().isoformat(),
        }
        run = request.run
        if run is None:
            return evidence
        evidence["screenshot"] = await _best_effort(run.session.capture_state(label="failure"))
        content = getattr(run.driver.page, "content", None)
        if content is not None:
            evidence["dom"] = await _best_effort(content())
        return evidence

    async def _record_failure(
        self,
        request: SubmissionRequest,
        error: Exception,
        status: ApplicationStatus,
        events: list[DomainEvent],
    ) -> None:
        """Land the application in `FAILED` with its evidence, then re-raise.

        A transition that is no longer legal - because another actor
        already moved the application - is skipped rather than raised
        here: the original error is the one worth reporting. The
        evidence is written either way, because a failure nobody can
        read is the failure §44 is about.
        """
        evidence = await self._failure_evidence(request, str(error))
        with contextlib.suppress(PermanentError):
            await self._transition(request, status, ApplicationEvent.FAIL, events)
        await self._repository.record_failure_evidence(
            request.application_id,
            evidence=evidence,
            error=str(error),
        )

    # -- transitions and events ------------------------------------------

    async def _transition(
        self,
        request: SubmissionRequest,
        status: ApplicationStatus,
        event: ApplicationEvent,
        events: list[DomainEvent],
    ) -> ApplicationStatus:
        """Apply one event through the machine, and publish it.

        The machine is the only writer of `applications.status`
        outside the compare-and-set, so a status this use case
        reports is one the transition table allowed.
        """
        applied = await self._machine.transition(request.application_id, Event(event.value))
        if applied != _expected(status, event):
            raise PermanentError(
                "the state machine disagrees with the transition table",
                details={
                    "application_id": str(request.application_id),
                    "event": event.value,
                    "from": status.value,
                    "table_says": _expected(status, event).value,
                    "machine_said": applied.value,
                },
            )
        change = self._status_event(request, event, status, applied)
        events.append(change)
        await self._publish(change)
        return applied

    def _status_event(
        self,
        request: SubmissionRequest,
        event: ApplicationEvent,
        previous: ApplicationStatus,
        current: ApplicationStatus,
    ) -> DomainEvent:
        return DomainEvent(
            name=APPLICATION_STATUS_CHANGED,
            occurred_at=self._clock.now(),
            candidate_id=request.candidate_id,
            payload={
                "event": event.value,
                "previous": previous.value,
                "current": current.value,
                "mode": request.mode.value,
            },
            trace_id=request.trace_id,
            application_id=request.application_id,
            job_id=request.job_id,
        )

    async def _publish(self, event: DomainEvent) -> None:
        await self._events.publish(event)


def _named(failures: tuple[ChecklistFailure, ...]) -> str:
    """What the checklist refused, in one line.

    The reason is persisted on the application row and read by the candidate
    months later, long after the request body that carried the details is
    gone. A row that says only "the checklist failed" tells them nothing.
    """
    return "; ".join(
        f"{failure.code}: {failure.detail}"
        + (f" ({failure.field_id})" if failure.field_id is not None else "")
        for failure in failures
    )


def _expected(status: ApplicationStatus, event: ApplicationEvent) -> ApplicationStatus:
    """The table's answer for one event from one status."""
    return next_status(status, event)


async def _best_effort[T](produced: Coroutine[Any, Any, T]) -> T | None:
    """An artefact that could not be captured is absent, not fatal.

    Failing to take the screenshot of a submission that has already
    failed must not replace the real error with the error about the
    screenshot.
    """
    with contextlib.suppress(Exception):
        return await produced
    return None


def _mentions_salary(planned: PlannedField) -> bool:
    """Whether a field is a salary question by its own naming.

    The category is the primary signal; the name is the fallback for
    forms whose question the classifier could not categorise.
    """
    if planned.category is QuestionCategory.SALARY:
        return True
    named = f"{planned.field_id} {planned.label}".lower()
    return "salary" in named or "compensation" in named or "pay " in named


__all__ = [
    "APPROVED",
    "SKIPPED",
    "ApprovalDecision",
    "ChecklistFailure",
    "Confirmation",
    "SubmissionOutcome",
    "SubmissionRequest",
    "SubmitApplicationUseCase",
]
