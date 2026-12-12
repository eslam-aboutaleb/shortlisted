"""Deterministic application commands: the caller reasons, the app types.

This path exists for a caller that does its own reasoning - an agent that
reads the form, decides the answers with its user, and tells this app
exactly what to type. No model provider is involved anywhere in it:
`open_application` opens an owned job's application form and extracts it,
`list_application_answers` and `answer_application` carry the caller's
answers in, `fill_application` types exactly those answers and nothing
else, `get_application_preview` shows the caller the final snapshot the
server is about to act on, and `submit_application` clicks only when the
caller confirms that exact snapshot.

Every guard the web journey applies still applies here, unchanged: saved
exclusions and listing availability are enforced before a browser opens,
the mode ladder still decides what may submit, the submission checklist
still refuses unanswered required questions and any answer origin it
cannot accept, the preview token still binds the confirmation to the
snapshot the caller reviewed, the click is still serialised per
application, and the status change is still a compare-and-set on the
submission token. What this path never does is invent an answer: a
question the caller has not answered stays unanswered, and the checklist
refuses the submit until it is.
"""

from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any, cast

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncEngine

from app.application.answers.records import ApplicationAnswerRecord
from app.application.application.autopilot import AutopilotPolicy
from app.application.application.execute import FillApplicationUseCase, StartApplicationUseCase
from app.application.application.interrupts import TokenSigner
from app.application.application.managed_helpers import execution_request, pause_of
from app.application.application.plans import persist_application_plan
from app.application.application.policy import (
    enforce_listing_availability,
    enforce_saved_exclusions,
)
from app.application.application.recovery import refuse_unreconciled_job, requires_reconciliation
from app.application.application.runs import RunEntry, RunRegistry
from app.application.application.submit import (
    ApprovalDecision,
    SubmissionRequest,
    SubmitApplicationUseCase,
)
from app.application.capabilities.delivery import (
    OperationContext,
    OperationHandler,
    OperationOutcome,
)
from app.application.capabilities.external import ErrorCode, ToolError
from app.application.capabilities.operations import OperationState
from app.application.capabilities.reads import application_review_url
from app.application.connections.effective import require_service
from app.application.job.records import record_to_job
from app.domain.application.authorization import snapshot_hash
from app.domain.application.state_machine import assert_mode_allows_submission
from app.domain.common.clock import Clock, SystemClock, UuidGenerator
from app.domain.common.errors import BlockedError, NeedsUserActionError, PermanentError
from app.domain.common.ids import ApplicationId, CandidateId, JobId, ResumeId
from app.domain.connections.capability import ServiceType
from app.domain.job.job import Job
from app.domain.ports import (
    ApplicationRecord,
    ApplicationStatus,
    Event,
    OperationMode,
    UnitOfWork,
)
from app.domain.resume import to_selection_resume
from app.infrastructure.application.autopilot_log import SqlAutopilotEventLog
from app.infrastructure.application.state_machine import ApplicationStateMachineAdapter
from app.infrastructure.application.submission_authorization import SqlSubmissionAuthorizer
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.events.bus import InProcessEventBus
from app.interfaces.api.submission_policy import submission_policy_check
from app.interfaces.api.submission_preview import final_snapshot, preview_token, verify_preview

EngineFactory = Callable[[UnitOfWork, Any, CandidateId, OperationContext], Awaitable[Any]]
BrowserLease = Callable[[str, str], Awaitable[bool]]
BrowserRelease = Callable[[str, str], Awaitable[None]]

_MODES: dict[str, OperationMode] = {
    "fill_only": OperationMode.FILL_ONLY,
    "review_and_submit": OperationMode.REVIEW_AND_SUBMIT,
    "autopilot": OperationMode.AUTOPILOT,
}

_MAX_ANSWERS = 100

#: Phrases that mark the autopilot gate's own refusals.
_AUTOPILOT_REFUSALS = ("the autopilot", "autopilot mode")


class DeterministicApplyCommands:
    """The owned commands behind the deterministic application tools."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        registry: RunRegistry,
        engine_factory: EngineFactory,
        acquire: BrowserLease,
        release: BrowserRelease,
        signer: TokenSigner,
        db_engine: AsyncEngine,
        request_factory: Callable[[], Request],
        ui_base_url: str,
        clock: Clock | None = None,
    ) -> None:
        self.uow_factory, self.registry, self.engine_factory = uow_factory, registry, engine_factory
        self.acquire, self.release, self.signer = acquire, release, signer
        self.db_engine = db_engine
        self.request_factory, self.ui_base_url = request_factory, ui_base_url
        self.clock = clock or SystemClock()

    def handlers(self) -> dict[str, OperationHandler]:
        return {
            "open_application": self.open,
            "submit_application": self.submit,
        }

    async def open(self, context: OperationContext) -> OperationOutcome:
        """Create the application, open its form and extract it - nothing more.

        Filling is `fill_application`'s job, exactly as the web journey
        leaves filling to the start endpoint: this command stops with the
        form read and the run held in the registry, so the caller reviews
        the plan before anything is typed.

        The record commits before the browser lease is taken: the lease
        checks ownership in its own session, which cannot see an
        uncommitted row. A failure after that commit leaves the record
        DISCOVERED with no browser - visible in the web UI, retryable with
        a fresh key, and never mistaken for a run.
        """
        owner = CandidateId(context.record.principal)
        args = context.record.arguments
        job_id = JobId(str(args["job_id"]))
        mode = _MODES.get(str(args.get("mode") or "fill_only"))
        if mode is None:
            raise ToolError(
                ErrorCode.INVALID_ARGUMENTS,
                "mode must be fill_only, review_and_submit or autopilot.",
            )
        if mode is OperationMode.AUTOPILOT:
            self._autopilot_policy()
        user_answers = args.get("user_answers") or {}
        job, record, replay = await self._record_for_open(
            context, owner, job_id, mode, url_override=str(args.get("url") or "")
        )
        if replay is not None:
            return replay
        await context.checkpoint(
            {
                "application_id": str(record.id),
                "opened_browser": None,
                "review_url": application_review_url(self.ui_base_url, str(record.id)),
            }
        )
        try:
            acquired = await self.acquire(str(record.id), str(owner))
        except (NeedsUserActionError, BlockedError) as exc:
            raise ToolError(
                ErrorCode.USER_ACTION_REQUIRED,
                "Review browser ownership and account permissions in the web UI.",
            ) from exc
        if not acquired:
            raise ToolError(
                ErrorCode.USER_ACTION_REQUIRED, "Recover the browser owner in the web UI."
            )
        try:
            async with self.uow_factory() as work:
                try:
                    await require_service(work, str(owner), ServiceType.BROWSER)
                except (NeedsUserActionError, BlockedError) as exc:
                    raise ToolError(
                        ErrorCode.USER_ACTION_REQUIRED,
                        "Review browser ownership and account permissions in the web UI.",
                    ) from exc
                documents = await work.repositories.resumes.list_for_candidate(candidate_id=owner)
                engine = await self.engine_factory(work, job, owner, context)
                outcome = await StartApplicationUseCase(engine).execute(
                    execution_request(
                        record=record,
                        job=job,
                        ids=UuidGenerator(),
                        resumes=tuple(to_selection_resume(document) for document in documents),
                        user_answers=user_answers,
                        url=str(args.get("url") or job.apply_url or ""),
                    )
                )
                try:
                    await persist_application_plan(
                        work, record=record, plan=outcome.plan, ids=UuidGenerator()
                    )
                    await work.commit()
                except BaseException:
                    await _close_quietly(outcome.run)
                    raise
        except BaseException:
            await self.release(str(record.id), str(owner))
            raise
        if outcome.run is not None:
            self.registry.put(record.id, RunEntry(run=outcome.run))
            await context.checkpoint(
                {
                    "application_id": str(record.id),
                    "opened_browser": True,
                    "browser_session_id": str(outcome.run.checkpoint.session_id),
                    "review_url": application_review_url(self.ui_base_url, str(record.id)),
                }
            )
        return self._open_result(record, self.registry.get(record.id))

    async def _record_for_open(
        self,
        context: OperationContext,
        owner: CandidateId,
        job_id: JobId,
        mode: OperationMode,
        url_override: str = "",
    ) -> tuple[Job, ApplicationRecord, OperationOutcome | None]:
        """Load and guard the job, then commit the DISCOVERED record.

        The record commits here, before the browser lease is taken: the
        lease checks ownership in its own session, which cannot see an
        uncommitted row. A replayed idempotency key returns its outcome
        instead of a fresh record.
        """
        async with self.uow_factory() as work:
            stored = await work.repositories.jobs.get(job_id, candidate_id=owner)
            if stored is None:
                raise ToolError(ErrorCode.NOT_FOUND, "No such job.")
            await refuse_unreconciled_job(work, owner, job_id)
            job = record_to_job(stored)
            try:
                await enforce_saved_exclusions(job, candidate_id=owner, uow=work)
                enforce_listing_availability(job)
            except (BlockedError, NeedsUserActionError, PermanentError) as exc:
                raise ToolError(ErrorCode.POLICY_BLOCKED, str(exc)) from exc
            if url_override and url_override != str(job.apply_url or ""):
                # The caller said where this job's form actually lives. Every
                # later stage - a resume, and the real run behind a submit -
                # starts from the stored apply_url, so the override is
                # persisted rather than honored for this one open.
                stored = await work.repositories.jobs.save_listing_details(
                    replace(stored, apply_url=url_override)
                )
                job = record_to_job(stored)
            replayed = await work.repositories.applications.get_by_idempotency_key(
                candidate_id=owner,
                idempotency_key=context.record.idempotency_key,
            )
            if replayed is not None:
                if str(replayed.job_id) != str(job.id):
                    raise ToolError(
                        ErrorCode.CONFLICT,
                        "this idempotency key was already used for a different job",
                    )
                await work.commit()
                return job, replayed, self._open_result(replayed, self.registry.get(replayed.id))
            now = self.clock.now()
            record = ApplicationRecord(
                id=ApplicationId(UuidGenerator().new_id()),
                candidate_id=owner,
                job_id=job.id,
                status=ApplicationStatus.DISCOVERED,
                mode=mode,
                idempotency_key=context.record.idempotency_key,
                attempt=1,
                submission_token=UuidGenerator().new_id(),
                created_at=now,
                updated_at=now,
            )
            await work.repositories.applications.create(record)
            await work.commit()
        return job, record, None

    async def _release_held_run(self, record: ApplicationRecord, entry: RunEntry) -> None:
        """End this application's hold on its browser and its lease."""
        await _release_the_run(self.registry, record.id, entry)
        await self.release(str(record.id), str(record.candidate_id))

    async def _verified_or_pause(
        self,
        work: UnitOfWork,
        *,
        record: ApplicationRecord,
        entry: RunEntry,
        owner: CandidateId,
        args: dict[str, Any],
        token: str,
    ) -> tuple[Job, dict[str, Any]] | OperationOutcome:
        """The confirmed snapshot, or the pause a stale token earns.

        The token was minted on a snapshot this run no longer matches -
        the dry run's, when the real fill just replaced it, or any older
        preview. A mismatch is a pause, not a failure: the run stays open,
        the caller previews what is filled now and confirms that, exactly
        as the web journey previews the real run before approving it.
        Returning rather than raising is what keeps the browser open -
        the dispatch wrapper tears down the run of any op that raises.
        """
        try:
            return await self._verified_snapshot(
                work, record=record, entry=entry, owner=owner, args=args, token=token
            )
        except ToolError as exc:
            if exc.code is not ErrorCode.USER_ACTION_REQUIRED:
                raise
            return self._preview_again(record, entry, exc)

    def _preview_again(
        self, record: ApplicationRecord, entry: RunEntry, exc: ToolError
    ) -> OperationOutcome:
        """The pause a stale preview token earns: the real run waits, open."""
        assert entry.outcome is not None  # the caller checked before refusing
        return OperationOutcome(
            OperationState.NEEDS_USER_ACTION,
            {
                "application_id": str(record.id),
                "status": entry.outcome.status.value,
                "submitted": False,
                "opened_browser": True,
                "browser_session_id": str(entry.run.checkpoint.session_id),
                "review_url": application_review_url(self.ui_base_url, str(record.id)),
                "error": {"code": "user_action_required", "message": str(exc)},
                "next": (
                    "The real run is filled and waiting. Review it with "
                    "get_application_preview, then submit again with the "
                    "new preview_token."
                ),
            },
        )

    async def _real_run(
        self,
        work: UnitOfWork,
        context: OperationContext,
        record: ApplicationRecord,
        owner: CandidateId,
    ) -> RunEntry:
        """Start and fill the submittable run a dry run only rehearsed.

        Mirrors the web journey's real start: same record, the stored
        answers the candidate typed, `dry_run=False` - so the outcome's
        own verdict (at review, unpaused, mode permitting) is what the
        submit checks next, and a form that changed since the preview is
        caught by the snapshot check below, not trusted.
        """
        try:
            assert_mode_allows_submission(record.mode)
        except PermanentError as exc:
            raise ToolError(ErrorCode.POLICY_BLOCKED, str(exc)) from exc
        if record.status is ApplicationStatus.DRY_RUN_COMPLETED:
            # The caller's confirm is the web journey's retry click: the
            # table's one edge out of a dry run's rest state leads back to
            # DISCOVERED, and the real run starts from the top of the
            # lifecycle and passes review again like any other.
            machine = ApplicationStateMachineAdapter(work.repositories.applications)
            applied = await machine.transition(record.id, Event.RETRY)
            if applied is not ApplicationStatus.DISCOVERED:
                raise ToolError(
                    ErrorCode.CONFLICT,
                    f"The application cannot be retried from {record.status.value}.",
                )
            record = replace(record, status=applied)
        stored = await work.repositories.jobs.get(record.job_id, candidate_id=owner)
        if stored is None:
            raise ToolError(ErrorCode.NOT_FOUND, "No such job.")
        job = record_to_job(stored)
        if not await self.acquire(str(record.id), str(owner)):
            raise ToolError(
                ErrorCode.USER_ACTION_REQUIRED, "Recover the browser owner in the web UI."
            )
        try:
            rows = await work.repositories.answers.list_for_application(
                candidate_id=owner, application_id=record.id
            )
            answers = {row.field_id: row.value for row in rows if row.edited_by_user and row.value}
            documents = await work.repositories.resumes.list_for_candidate(candidate_id=owner)
            resumes = tuple(to_selection_resume(document) for document in documents)
            engine = await self.engine_factory(work, job, owner, context)
            started = await StartApplicationUseCase(engine).execute(
                execution_request(
                    record=record,
                    job=job,
                    ids=UuidGenerator(),
                    resumes=resumes,
                    user_answers=answers,
                    url=str(job.apply_url or ""),
                )
            )
            if started.run is None:
                raise ToolError(
                    ErrorCode.USER_ACTION_REQUIRED,
                    "The browser could not open the application; recover it in the web UI.",
                )
            entry = RunEntry(run=started.run)
            try:
                # The start's own status seeds the fill's request, exactly
                # as the web start endpoint passes `planned_status`: one run
                # is one walk, and the fill must not re-assert the row's
                # status from before the start planned (a dry run's rest
                # state, DRY_RUN_COMPLETED, is the case in point).
                filled = await FillApplicationUseCase(engine).execute(
                    execution_request(
                        record=record,
                        job=job,
                        ids=UuidGenerator(),
                        resumes=resumes,
                        user_answers=answers,
                        url=started.run.checkpoint.url,
                        dry_run=False,
                        status=started.status,
                    ),
                    run=started.run,
                    pause=None,
                )
            except BaseException:
                await _close_quietly(started.run)
                raise
            entry.outcome = filled
            await persist_application_plan(
                work, record=record, plan=filled.plan, ids=UuidGenerator()
            )
        except BaseException:
            await self.release(str(record.id), str(owner))
            raise
        self.registry.put(record.id, entry)
        await context.checkpoint(
            {
                "application_id": str(record.id),
                "opened_browser": True,
                "browser_session_id": str(entry.run.checkpoint.session_id),
                "review_url": application_review_url(self.ui_base_url, str(record.id)),
            }
        )
        return entry

    @staticmethod
    def _refuse_unsubmittable(record: ApplicationRecord, entry: RunEntry | None) -> None:
        """Every run-state refusal, asked of the live run rather than inferred.

        The mode ladder first, so a prepare-only or fill-only run is told
        exactly what it may not do rather than that it has nothing to submit;
        then the run's own verdict on itself - held, at review, unpaused -
        because the row says what the application may become while the run
        says what the browser can do right now.
        """
        try:
            assert_mode_allows_submission(record.mode)
        except PermanentError as exc:
            raise ToolError(ErrorCode.POLICY_BLOCKED, str(exc)) from exc
        if entry is None or entry.outcome is None:
            raise ToolError(
                ErrorCode.USER_ACTION_REQUIRED,
                "The live browser is unavailable; open the application again.",
            )
        if entry.control_owner is not None:
            raise ToolError(
                ErrorCode.USER_ACTION_REQUIRED,
                "Hand browser control back in the web UI before continuing.",
            )
        paused = entry.pause is not None or pause_of(entry) is not None
        if paused or not entry.outcome.can_submit:
            raise ToolError(
                ErrorCode.USER_ACTION_REQUIRED,
                "This run is not at a review page ready to submit; fill it and resolve "
                "what it is asking first.",
            )

    async def _verified_snapshot(
        self,
        work: UnitOfWork,
        *,
        record: ApplicationRecord,
        entry: RunEntry,
        owner: CandidateId,
        args: dict[str, Any],
        token: str,
    ) -> tuple[Any, dict[str, Any]]:
        """The final snapshot of the live form, verified against the caller's token."""
        stored = await work.repositories.jobs.get(record.job_id, candidate_id=owner)
        if stored is None:
            raise ToolError(ErrorCode.NOT_FOUND, "No such job.")
        job = record_to_job(stored)
        documents = await work.repositories.resumes.list_for_candidate(candidate_id=owner)
        resumes = tuple(to_selection_resume(document) for document in documents)
        try:
            snapshot = await final_snapshot(
                record=record,
                job=job,
                entry=entry,
                resumes=resumes,
                resume_id=args.get("resume_id"),
            )
            verify_preview(token, snapshot, self.clock.now(), self.signer)
        except NeedsUserActionError as exc:
            raise ToolError(ErrorCode.USER_ACTION_REQUIRED, str(exc)) from exc
        return job, snapshot

    def _open_result(self, record: ApplicationRecord, entry: RunEntry | None) -> OperationOutcome:
        plan = entry.outcome.plan if entry is not None and entry.outcome is not None else None
        return OperationOutcome(
            OperationState.SUCCEEDED,
            {
                "application_id": str(record.id),
                "status": record.status.value,
                "mode": record.mode.value,
                "opened_browser": entry is not None,
                "browser_session_id": (
                    str(entry.run.checkpoint.session_id) if entry is not None else None
                ),
                "review_url": application_review_url(self.ui_base_url, str(record.id)),
                "plan": _plan_result(plan) if plan is not None else None,
                "approved": False,
                "submitted": False,
                "requires_human_review": True,
                "next": (
                    "Review the plan, answer its questions with answer_application, "
                    "then fill with fill_application."
                ),
            },
        )

    def _autopilot_policy(self) -> AutopilotPolicy:
        """The autopilot bounds, or a refusal when autopilot is not enabled."""
        settings = self.request_factory().app.state.settings
        if not settings.autopilot.enabled:
            # The tool is not even offered in this state; a stale queued
            # command or a direct call meets the same answer.
            raise ToolError(
                ErrorCode.POLICY_BLOCKED,
                "Submitting over MCP is available only while autopilot is enabled "
                "(APP_AUTOPILOT__ENABLED=true). Submit from the web UI instead.",
            )
        return AutopilotPolicy.from_settings(settings)

    def _submit_result(
        self, record: ApplicationRecord, outcome: Any, policy: AutopilotPolicy
    ) -> OperationOutcome:
        return OperationOutcome(
            OperationState.UNCERTAIN
            if outcome.status is ApplicationStatus.SUBMISSION_UNCERTAIN
            else OperationState.SUCCEEDED,
            {
                "application_id": str(record.id),
                "status": outcome.status.value,
                "submitted": outcome.submitted,
                "duplicate": outcome.duplicate,
                "dry_run": policy.dry_run and not outcome.submitted,
                "confirmation": (
                    outcome.confirmation.as_payload() if outcome.confirmation is not None else None
                ),
                "review_url": application_review_url(self.ui_base_url, str(record.id)),
                **({"captcha": outcome.captcha} if getattr(outcome, "captcha", None) else {}),
            },
        )

    @staticmethod
    def _confirmed_token(args: dict[str, Any]) -> str:
        """The preview token, once the caller has confirmed; refuse otherwise."""
        if args.get("confirm") is not True:
            raise ToolError(
                ErrorCode.INVALID_ARGUMENTS,
                "Pass confirm: true with the preview token to submit.",
            )
        token = args.get("preview_token")
        if not token:
            raise ToolError(
                ErrorCode.INVALID_ARGUMENTS,
                "Review the final values with get_application_preview and pass its preview_token.",
            )
        return str(token)

    @staticmethod
    def _already_submitted(record: ApplicationRecord) -> OperationOutcome:
        return OperationOutcome(
            OperationState.SUCCEEDED,
            {
                "application_id": str(record.id),
                "status": ApplicationStatus.SUBMITTED.value,
                "submitted": True,
                "duplicate": True,
                "dry_run": False,
                "confirmation": None,
            },
        )

    @staticmethod
    async def _autopilot_record(
        work: UnitOfWork, application_id: ApplicationId, owner: CandidateId
    ) -> ApplicationRecord:
        """The owned application, which must have been prepared in AUTOPILOT mode."""
        record: ApplicationRecord | None = await work.repositories.applications.get(
            application_id, candidate_id=owner
        )
        if record is None:
            raise ToolError(ErrorCode.NOT_FOUND, "No such application.")
        if record.mode is not OperationMode.AUTOPILOT:
            raise ToolError(
                ErrorCode.POLICY_BLOCKED,
                "Only an application prepared in AUTOPILOT mode can be submitted over "
                "MCP. Submit this one from the web UI.",
            )
        if requires_reconciliation(record):
            raise ToolError(
                ErrorCode.USER_ACTION_REQUIRED,
                "A prior submission may have reached the employer. Inspect its confirmation "
                "and reconcile the outcome before opening or submitting another browser run.",
            )
        return record

    async def submit(self, context: OperationContext) -> OperationOutcome:
        """Click the submit control for a snapshot the caller confirmed.

        The request carries its own authorization, so a confirmation given
        to an earlier call authorises nothing: `confirm: true` and the
        preview token `get_application_preview` just minted are both
        required, the token is verified against a snapshot built at click
        time, and a form that changed since the preview is refused rather
        than submitted.
        """
        owner = CandidateId(context.record.principal)
        args = context.record.arguments
        policy = self._autopilot_policy()
        token = self._confirmed_token(args)
        application_id = ApplicationId(str(args["application_id"]))
        async with self.registry.submit_guard(application_id), self.uow_factory() as work:
            record = await self._autopilot_record(work, application_id, owner)
            if record.status is ApplicationStatus.SUBMITTED:
                # The browser that submitted it is gone, so a second submit
                # has nothing left to click. The answer is the same
                # `duplicate` the use case reports for the same state.
                return self._already_submitted(record)
            entry = self.registry.get(application_id)
            if entry is not None and entry.outcome is not None and entry.outcome.dry_run:
                # Every MCP fill is a dry run: evidence for the caller, never
                # a submittable run. The click needs the real one, so the dry
                # run is released exactly as the web journey releases it when
                # the candidate starts the real run - the plan and the answers
                # it proved are persisted rows, and the real run costs one
                # more browser, not one more form.
                await self._release_held_run(record, entry)
                entry = None
            if entry is None:
                entry = await self._real_run(work, context, record, owner)
            self._refuse_unsubmittable(record, entry)
            assert entry is not None and entry.outcome is not None  # checked above
            verified = await self._verified_or_pause(
                work, record=record, entry=entry, owner=owner, args=args, token=token
            )
            if isinstance(verified, OperationOutcome):
                await work.commit()
                return verified
            job, snapshot = verified
            grant = await SqlSubmissionAuthorizer(self.db_engine).issue(
                str(owner),
                str(record.id),
                snapshot_hash(snapshot),
                self.clock.now(),
            )
            try:
                approval = ApprovalDecision(
                    approved=True,
                    eeo_legal=str(args.get("eeo_legal") or "skipped"),
                    notes=str(args.get("notes") or ""),
                    source="review",
                )
            except PermanentError as exc:
                raise ToolError(ErrorCode.INVALID_ARGUMENTS, str(exc)) from exc

            async def authorize_click(_submission: SubmissionRequest) -> None:
                await SqlSubmissionAuthorizer(self.db_engine).claim(
                    grant.id,
                    str(owner),
                    str(record.id),
                    snapshot_hash(snapshot),
                    self.clock.now(),
                )
                await require_service(work, str(owner), ServiceType.BROWSER)

            use_case = SubmitApplicationUseCase(
                repository=work.repositories.applications,
                state_machine=ApplicationStateMachineAdapter(work.repositories.applications),
                events=InProcessEventBus(),
                clock=self.clock,
                check_policy=submission_policy_check(
                    request=self.request_factory(),
                    uow=cast(SqlAlchemyUnitOfWork, work),
                    candidate_id=owner,
                ),
                autopilot=policy,
                autopilot_log=SqlAutopilotEventLog(self.db_engine),
            )
            guard = self.registry.submit_guard(record.id)
            try:
                outcome = await use_case.execute(
                    SubmissionRequest(
                        application_id=record.id,
                        candidate_id=owner,
                        job_id=record.job_id,
                        mode=record.mode,
                        job=job,
                        outcome=entry.outcome,
                        run=entry.run,
                        approval=approval,
                        resume_id=(
                            ResumeId(str(args["resume_id"]))
                            if args.get("resume_id") is not None
                            else None
                        ),
                        trace_id=str(context.record.id),
                        submit_guard=guard,
                        authorize=authorize_click,
                    )
                )
            except NeedsUserActionError as exc:
                # The candidate still has a question to answer. The dispatch
                # wrapper closes this run's browser; nothing is lost - the
                # plan and every answer are persisted rows, and the next
                # submit starts a fresh real run from them.
                await work.commit()
                raise ToolError(ErrorCode.USER_ACTION_REQUIRED, str(exc)) from exc
            except PermanentError as exc:
                await work.commit()
                if any(phrase in str(exc) for phrase in _AUTOPILOT_REFUSALS):
                    # The autopilot bounds said no (daily cap, switch off). The
                    # refusal receipt is already in the audit log; the caller
                    # gets a plain policy answer, not an unknown outcome.
                    raise ToolError(ErrorCode.POLICY_BLOCKED, str(exc)) from exc
                raise
            except BaseException:
                # Anything else has already been recorded on the row, and
                # the commit is what makes that record real. Without it the
                # transaction is rolled back on the way out and the
                # application stays reviewable for something that never
                # reached the employer. The browser itself is the dispatch
                # wrapper's to close: it owns the session, the registry and
                # the lease, and it marks the op's result accordingly.
                await work.commit()
                raise
            try:
                await work.commit()
            finally:
                await self._release_held_run(record, entry)
            return self._submit_result(record, outcome, policy)


async def read_answers(
    uow: UnitOfWork,
    *,
    candidate_id: CandidateId,
    application_id: ApplicationId,
) -> dict[str, Any]:
    """The persisted answers of one owned application, as the caller sees them."""
    async with uow:
        record = await uow.repositories.applications.get(application_id, candidate_id=candidate_id)
        if record is None:
            raise ToolError(ErrorCode.NOT_FOUND, "No such application.")
        rows = await uow.repositories.answers.list_for_application(
            candidate_id=candidate_id,
            application_id=record.id,
        )
        await uow.commit()
        return {
            "application_id": str(record.id),
            "status": record.status.value,
            "mode": record.mode.value,
            "answers": [_answer_result(row) for row in rows],
        }


async def record_answers(
    uow: UnitOfWork,
    registry: RunRegistry,
    *,
    candidate_id: CandidateId,
    application_id: ApplicationId,
    answers: dict[str, str],
) -> dict[str, Any]:
    """Record the caller's answers as the candidate's own.

    Each value is stored with origin `MANUAL`, `edited_by_user` - the only
    origin the submission checklist accepts for a salary, a demographic
    question or a checkbox, exactly as the web journey's typed answers are
    stored.
    """
    if not answers:
        raise ToolError(ErrorCode.INVALID_ARGUMENTS, "At least one answer is required.")
    if len(answers) > _MAX_ANSWERS:
        raise ToolError(ErrorCode.INVALID_ARGUMENTS, "Too many answers in one call.")
    async with uow:
        record = await uow.repositories.applications.get(application_id, candidate_id=candidate_id)
        if record is None:
            raise ToolError(ErrorCode.NOT_FOUND, "No such application.")
        # Read first: the response overlays what this call stored on what was
        # already persisted, so it never depends on the session flushing the
        # pending upserts into a re-read.
        rows = await uow.repositories.answers.list_for_application(
            candidate_id=candidate_id,
            application_id=record.id,
        )
        merged: dict[str, ApplicationAnswerRecord] = {row.field_id: row for row in rows}
        for field_id, value in answers.items():
            stored = ApplicationAnswerRecord(
                id=UuidGenerator().new_id(),
                candidate_id=str(candidate_id),
                application_id=str(record.id),
                field_id=field_id,
                question_text=field_id,
                question_type="TEXT",
                value=value,
                origin="MANUAL",
                confidence=None,
                needs_user_input=False,
                edited_by_user=True,
            )
            await uow.repositories.answers.upsert(stored)
            merged[field_id] = stored
        entry = registry.get(record.id)
        if entry is not None:
            entry.answers.update(answers)
        await uow.commit()
        return {
            "application_id": str(record.id),
            "status": record.status.value,
            "mode": record.mode.value,
            "answers": [_answer_result(row) for _, row in sorted(merged.items())],
        }


async def build_preview(
    uow: UnitOfWork,
    registry: RunRegistry,
    signer: TokenSigner,
    clock: Clock,
    *,
    candidate_id: CandidateId,
    application_id: ApplicationId,
    resume_id: str | None = None,
) -> dict[str, Any]:
    """The final snapshot the submit will act on, and the token that binds it.

    The snapshot is built from the owned plan and the live browser page -
    the values the employer's form actually holds - and the token expires
    with the same freshness window the web journey's review screen uses.
    """
    async with uow:
        record = await uow.repositories.applications.get(application_id, candidate_id=candidate_id)
        if record is None:
            raise ToolError(ErrorCode.NOT_FOUND, "No such application.")
        entry = registry.get(record.id)
        stored = await uow.repositories.jobs.get(record.job_id, candidate_id=candidate_id)
        if stored is None:
            raise ToolError(ErrorCode.NOT_FOUND, "No such job.")
        job = record_to_job(stored)
        documents = await uow.repositories.resumes.list_for_candidate(candidate_id=candidate_id)
        resumes = tuple(to_selection_resume(document) for document in documents)
        try:
            snapshot = await final_snapshot(
                record=record,
                job=job,
                entry=entry,
                resumes=resumes,
                resume_id=resume_id,
            )
        except NeedsUserActionError as exc:
            raise ToolError(ErrorCode.USER_ACTION_REQUIRED, str(exc)) from exc
        now = clock.now()
        await uow.commit()
        return {
            "application_id": str(record.id),
            "status": record.status.value,
            "snapshot": snapshot,
            "preview_token": preview_token(snapshot, now, signer),
            "expires_in_seconds": 600,
            "submit_with": (
                "submit_application with confirm: true and this preview_token; a form that "
                "changes after this snapshot is refused."
            ),
        }


async def read_confirmation(
    uow: UnitOfWork,
    *,
    candidate_id: CandidateId,
    application_id: ApplicationId,
) -> dict[str, Any]:
    """What the application became, including the submission's evidence."""
    async with uow:
        record = await uow.repositories.applications.get(application_id, candidate_id=candidate_id)
        if record is None:
            raise ToolError(ErrorCode.NOT_FOUND, "No such application.")
        await uow.commit()
        return {
            "application_id": str(record.id),
            "status": record.status.value,
            "mode": record.mode.value,
            "submitted": record.status is ApplicationStatus.SUBMITTED,
            "submitted_at": (
                record.submitted_at.isoformat() if record.submitted_at is not None else None
            ),
            "confirmation_ref": record.confirmation_ref,
            "confirmation": (
                dict(record.confirmation_evidence)
                if record.confirmation_evidence is not None
                else None
            ),
        }


def _answer_result(row: ApplicationAnswerRecord) -> dict[str, Any]:
    return {
        "id": row.id,
        "field_id": row.field_id,
        "question_text": row.question_text,
        "value": row.value,
        "origin": row.origin,
        "needs_user_input": row.needs_user_input,
        "edited_by_user": row.edited_by_user,
    }


def _plan_result(plan: Any) -> dict[str, Any]:
    """The plan, as the deterministic caller needs it: every field to answer."""
    return {
        "job_id": str(plan.job_id),
        "application_id": (str(plan.application_id) if plan.application_id is not None else None),
        "resume_id": (str(plan.resume_id) if plan.resume_id is not None else None),
        "mode": plan.mode.value,
        "complexity": (plan.complexity.score if plan.complexity is not None else None),
        "warnings": list(plan.warnings),
        "fields": [
            {
                "field_id": field.field_id,
                "label": field.label,
                "kind": field.kind.value,
                "required": field.required,
                "answer": field.answer,
                "origin": field.origin.value,
                "answered": field.is_answered,
                "needs_user": field.needs_user,
            }
            for field in plan.fields
        ],
        "unanswered_required": [field.field_id for field in plan.required_unanswered],
    }


async def _close_quietly(run: Any) -> None:
    """Close a browser this command is finished with, and say so if it fights.

    Mirrors the web journey: the answer this command owes its caller is the
    application's own, not the shutdown's, so a close that raises is
    suppressed and logged rather than allowed to roll back a committed row.
    """
    if run is None:
        return
    import logging

    try:
        await run.session.close()
    except Exception:
        logging.getLogger(__name__).warning("browser close after apply command failed")


async def _release_the_run(
    registry: RunRegistry, application_id: ApplicationId, entry: RunEntry
) -> None:
    """End this application's hold on its browser, after the commit decided."""
    registry.remove(application_id)
    await _close_quietly(entry.run)
