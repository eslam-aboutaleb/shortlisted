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
* **The candidate.** No explicit candidate authorization, no submission.
  The decision is data the API carries, and the EEO/LEGAL disposition
  is part of it, because "the model handled the demographic questions"
  is not a decision a candidate ever made.

**And the stop gate, which outranks all three at the moment of the
click.** The candidate's authorization was given against the system
as it was when they chose to submit; the switch that now says stop was
thrown after that. So `execute` asks the live question - a STOP file
or the settings toggle, read fresh from the filesystem - immediately
before `_submit_once`, and a stopped system refuses with
`BlockedError(rule="system_stopped")` and a `system.stopped` event
rather than clicking (spec §43, `constraint.submission_approval_freshness`).

The final status change is the one transition that does not go
through `ApplicationStateMachine.transition()`: it goes through the
repository's compare-and-set on the submission token, because that
is the only place the token can be checked atomically with the
write. Every other transition - approval, uncertainty, failure -
goes through the machine, and the machine's table is what makes a
second submit after `SUBMITTED` illegal rather than merely unlikely.

The click is serialised, not merely checked afterwards. The
compare-and-set is the second line of defence and always was; the
first is a guard taken before the vendor's control is touched and
held until the compare-and-set has answered, so two submits that
arrive together produce one click and one duplicate rather than two
clicks and an argument.

Approval is idempotent with respect to the persisted status. A
process that dies between the `SUBMITTING` commit and the vendor's
submit control leaves a row the table has no `USER_APPROVED` edge
out of; re-applying the approval there would raise outside the
failure handler and strand the application in a state `SUBMITTABLE_STATES`
says it may still submit from. So the approval is applied only when the
row has not been approved yet, and the machine stays the sole writer
of every status that is applied.

Refusing and failing are different answers, and this controller now
gives them. A form the candidate has not finished answering - a
required field the plan could not fill, a salary or demographic
question the plan answered from somewhere other than the candidate -
is *not yet answerable*: nothing has been sent, nothing has broken,
and the vendor is not involved. That is a question for the human
(`NeedsUserActionError`, 409) and it records nothing. Only a refusal
that happens with the vendor - a page with no submit control, an
adapter that stops answering, a checklist that catches a claim the
candidate never made - is a failure, and a failure lands in `FAILED`
with a screenshot, the DOM and the error on the row itself, so the
candidate can see what they sent and what the vendor said back
(spec §44). An optional question the candidate left blank is
information for the review screen, never a refusal: the checklist
blocks on required fields only.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import asdict, dataclass
from datetime import datetime
from types import TracebackType
from typing import Any, Final, Protocol
from urllib.parse import urlparse

from app.application.application.autopilot import (
    AutopilotEventLog,
    AutopilotPolicy,
    assert_autopilot_allows_submission,
)
from app.application.application.execute import (
    APPLICATION_STATUS_CHANGED,
    FillOutcome,
    StartedRun,
)
from app.application.application.planner import ApplicationPlan, FieldOrigin, PlannedField
from app.application.application.recovery import refuse_unreconciled_submission
from app.application.system.stop_policy import StopPolicy
from app.config.settings import Settings, get_settings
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
from app.domain.common.text_norm import stable_hash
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

#: The dispositions a candidate can take on the EEO/LEGAL block.
#:
#: Two, no third: either the candidate approved the block, or the form
#: asked nothing and the candidate skipped it. "The system decided" is
#: not a disposition, which is why it is not a member.
APPROVED: Final[str] = "approved"
SKIPPED: Final[str] = "skipped"
_EEO_DISPOSITIONS: Final[frozenset[str]] = frozenset({APPROVED, SKIPPED})

#: Fields whose answer is the candidate's own to give, by category.
_PROTECTED_CATEGORIES: Final[frozenset[QuestionCategory]] = frozenset(
    {QuestionCategory.SALARY, QuestionCategory.EEO, QuestionCategory.LEGAL}
)
_APPROVAL_SOURCES: Final[frozenset[str]] = frozenset({"review", "autopilot"})


_LOG = logging.getLogger(__name__)

#: How long a click may take to show its confirmation. Employer pages are
#: single-page apps: the thank-you view paints a moment after the click, and
#: reading the page at the instant of the click reports a landed application
#: as unconfirmed.
CONFIRMATION_WAIT_SECONDS: Final[float] = 20.0
CONFIRMATION_POLL_SECONDS: Final[float] = 1.0


class CaptchaChallengeShownError(Exception):
    """A visible CAPTCHA challenge appeared after the click.

    The run stops here: it is never solved, bypassed or sent to a solver. The
    caller returns the details to the host agent, who tells the user.
    """

    def __init__(self, kind: str) -> None:
        super().__init__(f"a visible {kind} challenge appeared after submit")
        self.kind = kind


async def _await_confirmed(adapter: Any, page: Any) -> bool:
    """Poll the page for the employer's confirmation, bounded.

    When none appears the page's address and a short text excerpt are logged,
    so an uncertain outcome leaves evidence of what the employer showed
    instead of a bare status.
    """
    waited = 0.0
    while True:
        if await adapter.detect_submission(page):
            return True
        probe = getattr(adapter, "captcha_challenge", None)
        challenge = await probe(page) if probe is not None else None
        if challenge is not None:
            raise CaptchaChallengeShownError(challenge)
        if waited >= CONFIRMATION_WAIT_SECONDS:
            break
        await asyncio.sleep(CONFIRMATION_POLL_SECONDS)
        waited += CONFIRMATION_POLL_SECONDS
    with contextlib.suppress(Exception):
        text = await page.inner_text("body")
        alerts = await page.eval_on_selector_all(
            "[role=alert], [class*=rror], [class*=nvalid], [class*=pam]",
            "els => els.map(e => (e.innerText || '').trim()).filter(Boolean).slice(0, 8)",
        )
        _LOG.warning(
            "no confirmation after submit: url=%s alerts=%r tail=%r",
            page.url,
            alerts,
            text[-500:],
        )
    return False


class ApprovalDecision:
    """The candidate's explicit decision to submit (spec §30).

    `approved` is the decision itself. `eeo_legal` records what the
    candidate did with the EEO/LEGAL block - approved it, or skipped it
    because the form asked nothing. The decision can come from the review
    screen after reviewing the exact final values; `source`
    and `notes` record which path was used.
    """

    __slots__ = ("approved", "eeo_legal", "notes", "source")

    def __init__(
        self,
        *,
        approved: bool,
        eeo_legal: str = SKIPPED,
        notes: str = "",
        source: str = "review",
    ) -> None:
        if eeo_legal not in _EEO_DISPOSITIONS:
            raise PermanentError(
                "the EEO/LEGAL disposition must be approved or skipped",
                details={"eeo_legal": eeo_legal},
            )
        if source not in _APPROVAL_SOURCES:
            raise PermanentError(
                "the submission authorization source is not supported",
                details={"source": source},
            )
        self.approved = approved
        self.eeo_legal = eeo_legal
        self.notes = notes
        self.source = source

    def __repr__(self) -> str:
        return (
            f"ApprovalDecision(approved={self.approved!r}, "
            f"eeo_legal={self.eeo_legal!r}, source={self.source!r})"
        )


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


class SubmitGuard(Protocol):
    """What serialises one application's submits around its click.

    Declared as a protocol because the guard itself lives in the run
    registry (`application/runs.py`), which already imports this
    module for the approval decision: naming it here would be the
    circle this avoids. A caller that holds the guard already - the
    API holds it across the submit and its commit - passes the same
    one, which re-enters for the task that took it.
    """

    async def __aenter__(self) -> None: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None: ...


def _guard_of(request: SubmissionRequest) -> contextlib.AbstractAsyncContextManager[None]:
    """The request's guard, or nothing to wait for.

    A request that carries no guard is submitted without serialisation -
    which is how every test that exercises one submission at a time runs.
    """
    if request.submit_guard is None:
        return contextlib.nullcontext()
    return request.submit_guard


@dataclass(frozen=True, slots=True)
class SubmissionRequest:
    """Everything a submission needs, and nothing it may invent.

    `outcome` is the filled run's outcome - it carries the merged
    plan, the attachments and the screenshots - and `run` is the
    live session the submit control is clicked through. A request
    without a run cannot submit, because the form is on a screen
    somewhere, not in a database.

    `submit_guard` is the per-application serialisation. It is taken
    before the click and held across the compare-and-set, so a second
    submit waits for the first instead of clicking beside it.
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
    submit_guard: SubmitGuard | None = None
    authorize: Callable[[SubmissionRequest], Awaitable[None]] | None = None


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
    captcha: dict[str, Any] | None = None


class SubmitApplicationUseCase:
    """Submit an explicitly authorized application, once, with proof.

    The order is the contract: mode gate, the row's own status, the
    stop gate, candidate decision, checklist, idempotent approval, click,
    confirmation, compare-and-set. Each stage refuses before the next
    one does any work, so a refused submission never touches a
    vendor's form.

    Everything from the row's own status onwards runs under the
    submit guard, and the row is read *again* inside it. A submit that
    waited for another one must not act on the status it read before
    it waited: the row it finds under the guard is the one that
    counts.

    The stop gate is asked *here*, inside `execute` and immediately
    before `_submit_once`, because a stop is only worth what it is
    worth at the instant it is checked. The authorization the request
    carries may have been given before the system was stopped, so the
    gate re-asks the live question
    instead of trusting that earlier decision (spec §43,
    `constraint.submission_approval_freshness`). A caller that wires
    no policy gets the configured one, which means the gate can never
    be quietly omitted.
    """

    def __init__(
        self,
        *,
        repository: ApplicationRepository,
        state_machine: ApplicationStateMachine,
        events: EventBus,
        clock: Clock,
        check_policy: Callable[[SubmissionRequest], Awaitable[None]],
        stop: StopPolicy | None = None,
        autopilot: AutopilotPolicy | None = None,
        autopilot_log: AutopilotEventLog | None = None,
    ) -> None:
        self._repository = repository
        self._machine = state_machine
        self._events = events
        self._clock = clock
        self._stop = stop
        self._check_policy = check_policy
        self._autopilot = autopilot
        self._autopilot_log = autopilot_log

    async def execute(self, request: SubmissionRequest) -> SubmissionOutcome:
        """Submit the application the request names, or refuse it."""
        assert_mode_allows_submission(request.mode)
        record = await self._repository.get_by_id(request.application_id)
        if (
            record is None
            or record.candidate_id != request.candidate_id
            or record.job_id != request.job_id
            or record.mode != request.mode
            or request.job.id != request.job_id
        ):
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
        # The stop gate: a live read of both triggers, taken between the
        # row's answers and the click, so a STOP file created while this
        # request was being reviewed still stops this submission. The
        # refusal is published as `system.stopped` before it is raised,
        # because an audit trail of a thing that did not happen is
        # exactly what a stop switch has to leave behind.
        stop = self._stop if self._stop is not None else StopPolicy.from_settings(_settings())
        await stop.refuse_if_stopped(
            candidate_id=request.candidate_id,
            clock=self._clock,
            events=self._events,
            trace_id=request.trace_id,
            application_id=request.application_id,
            job_id=request.job_id,
        )
        async with _guard_of(request):
            return await self._submit_once(request)

    async def _autopilot_gate(
        self, request: SubmissionRequest
    ) -> tuple[AutopilotPolicy, AutopilotEventLog]:
        """The autonomous mode's bounds, re-read at the click and receipted.

        A refusal is audited with its reason and then raised outside the
        failure-evidence path, because a guard doing its job is not a
        submission that failed.
        """
        policy = self._autopilot or AutopilotPolicy.from_settings(_settings())
        log = self._autopilot_log
        if log is None:
            raise PermanentError(
                "autopilot submission needs its audit log",
                details={"application_id": str(request.application_id)},
            )
        try:
            await assert_autopilot_allows_submission(
                policy=policy,
                log=log,
                candidate_id=request.candidate_id,
                at=self._clock.now(),
            )
        except PermanentError as refused:
            await log.record(
                candidate_id=request.candidate_id,
                application_id=request.application_id,
                job_id=request.job_id,
                event="refused",
                dry_run=policy.dry_run,
                at=self._clock.now(),
                detail={"reason": str(refused)},
            )
            raise
        await log.record(
            candidate_id=request.candidate_id,
            application_id=request.application_id,
            job_id=request.job_id,
            event="submit_attempted",
            dry_run=policy.dry_run,
            at=self._clock.now(),
        )
        return policy, log

    async def _submit_once(self, request: SubmissionRequest) -> SubmissionOutcome:
        """The submission itself, with the guard held around it.

        The row is re-read here rather than reused from `execute`: the
        guard was free when that read happened, and a submit that
        completed while this one waited has already clicked. Finding
        `SUBMITTED` now is the duplicate answer - the vendor has the
        application and this request must not send it again - and it
        is answered without touching the row, because a duplicate is
        not a failure and a failure would put evidence on a row that
        says the application was sent.
        """
        record = await self._repository.get_by_id(request.application_id)
        if (
            record is None
            or record.candidate_id != request.candidate_id
            or record.job_id != request.job_id
            or record.mode != request.mode
            or request.job.id != request.job_id
        ):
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
        refuse_unreconciled_submission(record)
        autopilot_policy: AutopilotPolicy | None = None
        autopilot_log: AutopilotEventLog | None = None
        if request.mode is OperationMode.AUTOPILOT:
            autopilot_policy, autopilot_log = await self._autopilot_gate(request)
        try:
            planned_hash = request.outcome.plan.listing_content_hash
            if planned_hash is not None and planned_hash != stable_hash(request.job.description):
                raise NeedsUserActionError(
                    "The listing changed since planning; review a fresh application plan"
                )
            await self._check_policy(request)
            approval = self._approval(request)
            unanswerable = self._unanswerable(request)
            if unanswerable:
                raise NeedsUserActionError(
                    f"the application is not ready to submit: {_named(unanswerable)}",
                    prompt="Answer the fields the submission is waiting on, then submit again.",
                    details={
                        "application_id": str(request.application_id),
                        "failures": [asdict(failure) for failure in unanswerable],
                    },
                )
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

        if (
            request.mode is OperationMode.AUTOPILOT
            and autopilot_policy is not None
            and autopilot_policy.dry_run
        ):
            # A dry run proves the whole path except the click: it fills,
            # it passes every check a live run passes, and then it leaves
            # the vendor untouched and the row exactly where review left
            # it. The receipt is the only thing it writes.
            assert autopilot_log is not None
            await autopilot_log.record(
                candidate_id=request.candidate_id,
                application_id=request.application_id,
                job_id=request.job_id,
                event="dry_run_completed",
                dry_run=True,
                at=self._clock.now(),
            )
            return SubmissionOutcome(
                application_id=request.application_id,
                candidate_id=request.candidate_id,
                job_id=request.job_id,
                status=record.status,
                submitted=False,
            )
        events: list[DomainEvent] = []
        # Annotated, not inferred: the `SUBMITTABLE_STATES` membership test
        # in `execute` narrows `status` to the literal members of that set,
        # and the approval transition returns any status at all.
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
        except NeedsUserActionError:
            raise
        except Exception as error:
            await self._record_failure(request, error, status, events)
            raise PermanentError(
                f"submission failed: {error}",
                details={"application_id": str(request.application_id)},
            ) from error

    # -- the checklist ---------------------------------------------------

    def _approval(self, request: SubmissionRequest) -> ApprovalDecision:
        """The candidate's decision, or a refusal naming what is missing.

        `AUTOPILOT` is the one mode that arrives without a fresh
        decision: its authorization is the standing opt-in, already
        re-checked against the live policy in `_submit_once` - this
        method never waives that check, it only records which kind of
        authorization the submit carried.
        """
        approval = request.approval
        if approval is None and request.mode is OperationMode.AUTOPILOT:
            return ApprovalDecision(approved=True, source="autopilot")
        if approval is None or not approval.approved:
            raise NeedsUserActionError(
                "submission needs an explicit approval from the candidate",
                prompt="Review the application or explicitly authorize submission.",
                details={"application_id": str(request.application_id)},
            )
        return approval

    def _unanswerable(self, request: SubmissionRequest) -> tuple[ChecklistFailure, ...]:
        """What only the candidate can supply, and has not (spec §30, §53).

        Two states, and neither is a failure: a *required* field the
        plan could not fill, and a field that is the candidate's own
        to answer - salary, EEO, LEGAL - that the plan filled from
        somewhere else. Both mean the candidate has not answered yet.
        Nothing has been sent, nothing has broken, and the vendor has
        seen none of it, so the honest answer is a question for the
        human (`NeedsUserActionError`) that records nothing: a `FAILED`
        row with a screenshot would tell the candidate the employer
        refused something that never reached the employer.
        """
        plan = request.outcome.plan
        failures: list[ChecklistFailure] = []
        for planned in plan.required_unanswered:
            failures.append(
                ChecklistFailure(
                    code="required_unanswered",
                    detail=f"{planned.label} is required and has no answer",
                    field_id=planned.field_id,
                )
            )
        for planned in plan.fields:
            if (
                not planned.is_answered
                or planned.origin is FieldOrigin.USER_PROVIDED
                or not (planned.category in _PROTECTED_CATEGORIES or _mentions_salary(planned))
            ):
                continue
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
        return tuple(failures)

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
        for warning in plan.warnings:
            # A warning about a *question* is the same state the
            # unanswerable check above already ruled on, and the
            # planner writes one for every field the candidate has yet
            # to answer, optional ones included. Treating it as a
            # refusal as well would block an application for ever
            # because a form asked an optional question the candidate
            # chose not to answer. `_question_warnings` re-derives
            # those from the plan's own fields; a warning it does not
            # reproduce is one the planner raised for another reason
            # and it refuses.
            if warning in _question_warnings(plan):
                continue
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
        """One field's provenance against the claims the fill must not make.

        A salary, EEO or LEGAL answer the plan filled from somewhere
        other than the candidate is asked for here: `_unanswerable` puts
        the question to them instead of failing the submission, because
        the vendor has seen nothing and the candidate has simply not
        answered yet.

        A checkbox is different. An unchecked box sends nothing, a
        checked one sends a claim - and ticking it is an act, not a
        value, so a box the plan checked from any other origin is
        refused even though it is also "just" an unanswered question.
        """
        if not planned.is_answered:
            return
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
        await self._check_policy(request)
        if request.authorize is None and request.mode is not OperationMode.AUTOPILOT:
            raise NeedsUserActionError("A final-preview submission authorization is required.")
        if request.authorize is not None:
            await request.authorize(request)
        try:
            clicked = await run.adapter.submit(page)
        except Exception:
            return await self._uncertain(request, status, events)
        if not clicked:
            raise PermanentError(
                "the review page offered no submit control",
                details={"application_id": str(request.application_id)},
            )
        try:
            confirmed = await _await_confirmed(run.adapter, page)
            confirmation = await self._confirmation(run) if confirmed else None
        except CaptchaChallengeShownError as shown:
            return await self._uncertain(
                request, status, events, captcha=await self._captcha_payload(run, shown.kind)
            )
        except Exception:
            return await self._uncertain(request, status, events)
        if confirmation is None or not confirmation.text.strip() or not confirmation.url:
            return await self._uncertain(request, status, events)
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
        if request.mode is OperationMode.AUTOPILOT and self._autopilot_log is not None:
            await self._autopilot_log.record(
                candidate_id=request.candidate_id,
                application_id=request.application_id,
                job_id=request.job_id,
                event="submitted",
                dry_run=False,
                at=self._clock.now(),
                detail={"confirmation_url": confirmation.url},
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

    async def _captcha_payload(self, run: StartedRun, kind: str) -> dict[str, Any]:
        """What the host agent needs to tell the user about a visible challenge."""
        page = run.driver.page
        screenshot: str | None = None
        with contextlib.suppress(Exception):
            screenshot = await run.session.capture_state(label="captcha")
        return {
            "kind": kind,
            "visible": True,
            "page_url": str(getattr(page, "url", "") or ""),
            "screenshot": screenshot,
            "solved": False,
            "what_the_agent_can_do": (
                "Tell the user a visible CAPTCHA challenge blocked the submit and nothing was "
                "sent. The plugin never solves it and never uses a solving service. The user can "
                "complete the application by hand at the page URL, or the agent can move on to "
                "another job."
            ),
        }

    async def _uncertain(
        self,
        request: SubmissionRequest,
        status: ApplicationStatus,
        events: list[DomainEvent],
        *,
        captcha: dict[str, Any] | None = None,
    ) -> SubmissionOutcome:
        uncertain = await self._transition(
            request, status, ApplicationEvent.SUBMISSION_UNVERIFIED, events
        )
        return SubmissionOutcome(
            application_id=request.application_id,
            candidate_id=request.candidate_id,
            job_id=request.job_id,
            status=uncertain,
            submitted=False,
            events=tuple(events),
            captcha=captcha,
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
        """The confirmation, carrying the candidate's EEO/LEGAL disposition.

        §53 makes the disposition part of the decision, and the audit
        trail records the authorization path rather than inferring it
        from a checkbox state. The compare-and-set is already writing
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
                "source": approval.source,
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


def _settings() -> Settings:
    """The process settings the configured stop policy is read from.

    Only the stop gate uses this. It has to: a gate a caller can leave
    unwired is a gate that gets left unwired, and this is the gate in
    front of the one irreversible act. The *decision* is still computed
    per call against the filesystem, never cached - these settings only
    say which files to stat.
    """
    return get_settings()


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


def _question_warnings(plan: ApplicationPlan) -> frozenset[str]:
    """The planner's warnings about questions, re-derived from the plan.

    The planner summarises the plan's own fields in words
    (`planner.py:_warnings`), so a checklist that reads those words back
    cannot tell a warning about a *question* from one about anything
    else without recomputing the same counts from the same fields. That
    is what this does.

    A warning the planner no longer writes with this wording is not
    reproduced here, so it is treated as a refusal - the safe direction
    to be wrong in.
    """
    warnings: set[str] = set()
    unanswered = sum(1 for planned in plan.fields if planned.is_required_unanswered)
    if unanswered:
        warnings.add(f"{unanswered} required questions are unanswered")
    awaiting = sum(1 for planned in plan.fields if planned.needs_user)
    if awaiting:
        warnings.add(f"{awaiting} questions need the candidate's own answer")
    return frozenset(warnings)


__all__ = [
    "APPROVED",
    "SKIPPED",
    "ApprovalDecision",
    "ChecklistFailure",
    "Confirmation",
    "SubmissionOutcome",
    "SubmissionRequest",
    "SubmitApplicationUseCase",
    "SubmitGuard",
]
