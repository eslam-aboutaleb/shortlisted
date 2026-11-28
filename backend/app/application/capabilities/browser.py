"""Optional assistance on an existing API-owned, explicitly human-driven browser.

The external caller cannot widen prepare-only authority, create an employer
session, supply credentials, or approve anything. Filling a review-and-submit
run is allowed because the engine stops at review either way; the click
itself belongs to `submit_application` in `apply.py`, which re-asks every
guard the web journey asks.
"""

from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

from app.application.application.execute import FillApplicationUseCase
from app.application.application.interrupts import ResumeInput, SpentResumeTokens, TokenSigner
from app.application.application.managed_helpers import execution_request, manual_pause, pause_of
from app.application.application.plans import persist_application_plan
from app.application.application.policy import (
    enforce_listing_availability,
    enforce_saved_exclusions,
)
from app.application.application.runs import RunEntry, RunRegistry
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
from app.domain.common.clock import SystemClock, UuidGenerator
from app.domain.common.errors import BlockedError, NeedsUserActionError
from app.domain.common.ids import ApplicationId, CandidateId
from app.domain.connections.capability import ServiceType
from app.domain.ports import ApplicationRecord, OperationMode, UnitOfWork
from app.domain.resume import to_selection_resume

EngineFactory = Callable[[UnitOfWork, Any, CandidateId, OperationContext], Awaitable[Any]]
BrowserLease = Callable[[str, str], Awaitable[bool]]


class ManagedBrowserCommands:
    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        registry: RunRegistry,
        engine_factory: EngineFactory,
        acquire: BrowserLease,
        signer: TokenSigner,
        spent: SpentResumeTokens,
        ui_base_url: str,
    ) -> None:
        self.uow_factory, self.registry, self.engine_factory = uow_factory, registry, engine_factory
        self.acquire, self.signer, self.spent, self.ui_base_url = (
            acquire,
            signer,
            spent,
            ui_base_url,
        )

    def handlers(self) -> dict[str, OperationHandler]:
        return dict.fromkeys(
            ["fill_application", "pause_application", "resume_application"], self.run
        )

    async def run(self, context: OperationContext) -> OperationOutcome:
        owner = CandidateId(context.record.principal)
        application_id = ApplicationId(context.record.arguments["application_id"])
        async with self.registry.submit_guard(application_id), self.uow_factory() as work:
            record: ApplicationRecord | None = await work.repositories.applications.get(
                application_id,
                candidate_id=owner,
            )
            if record is None:
                raise ToolError(ErrorCode.NOT_FOUND, "No such application.")
            if record.mode not in {
                OperationMode.FILL_ONLY,
                OperationMode.REVIEW_AND_SUBMIT,
                OperationMode.AUTOPILOT,
            }:
                raise ToolError(
                    ErrorCode.POLICY_BLOCKED,
                    "Select a fill-only, review-and-submit or autopilot run in the web UI first.",
                )
            await context.checkpoint(
                {
                    "application_id": str(application_id),
                    "opened_browser": None,
                    "review_url": application_review_url(self.ui_base_url, str(application_id)),
                }
            )
            entry = self.registry.get(application_id)
            if entry is None:
                raise ToolError(
                    ErrorCode.USER_ACTION_REQUIRED,
                    "The live browser is unavailable; recover it explicitly in the web UI.",
                )
            if entry.control_owner is not None:
                raise ToolError(
                    ErrorCode.USER_ACTION_REQUIRED,
                    "Hand browser control back in the web UI before continuing.",
                )
            try:
                acquired = await self.acquire(str(application_id), str(owner))
                await require_service(work, str(owner), ServiceType.BROWSER)
            except (NeedsUserActionError, BlockedError) as exc:
                raise ToolError(
                    ErrorCode.USER_ACTION_REQUIRED,
                    "Review browser ownership and account permissions in the web UI.",
                ) from exc
            if not acquired:
                raise ToolError(
                    ErrorCode.USER_ACTION_REQUIRED, "Recover the browser owner in the web UI."
                )
            await context.checkpoint(
                {
                    "application_id": str(application_id),
                    "opened_browser": True,
                    "browser_session_id": str(entry.run.checkpoint.session_id),
                    "review_url": application_review_url(self.ui_base_url, str(application_id)),
                }
            )
            await context.check_cancelled()
            if context.record.tool == "pause_application":
                await context.check_cancelled()
                await entry.run.session.promote_to_headed()
                entry.pause = pause_of(entry) or manual_pause(
                    record,
                    entry,
                    candidate_id=owner,
                    signer=self.signer,
                    ids=UuidGenerator(),
                    clock=SystemClock(),
                )
                return self._result(record, entry)
            try:
                await self._fill(work, record, entry, context)
                await work.commit()
            except (BlockedError, NeedsUserActionError) as exc:
                raise ToolError(
                    ErrorCode.USER_ACTION_REQUIRED,
                    "Review the browser, current listing and account permissions in the web UI.",
                ) from exc
            return self._result(record, entry)

    async def _fill(
        self,
        work: UnitOfWork,
        record: ApplicationRecord,
        entry: RunEntry,
        context: OperationContext,
    ) -> None:
        stored = await work.repositories.jobs.get(record.job_id, candidate_id=record.candidate_id)
        if stored is None:
            raise ToolError(ErrorCode.NOT_FOUND, "No such job.")
        job = record_to_job(stored)
        await enforce_saved_exclusions(job, candidate_id=record.candidate_id, uow=work)
        enforce_listing_availability(job)
        outstanding = pause_of(entry)
        resume = None
        if context.record.tool == "resume_application":
            if outstanding is None:
                raise ToolError(ErrorCode.CONFLICT, "There is no pause to resume.")
            self.spent.guard(outstanding.resume_token)
            resume = ResumeInput(token=outstanding.resume_token)
        elif outstanding is not None:
            return  # Filling cannot implicitly consume a human interrupt.
        elif entry.outcome is not None:
            return  # Completed fill is never walked again by a fresh operation.
        documents = await work.repositories.resumes.list_for_candidate(
            candidate_id=record.candidate_id
        )
        rows = await work.repositories.answers.list_for_application(
            candidate_id=record.candidate_id, application_id=record.id
        )
        answers = {row.field_id: row.value for row in rows if row.edited_by_user and row.value}
        engine = await self.engine_factory(work, job, record.candidate_id, context)
        filled = await FillApplicationUseCase(engine).execute(
            execution_request(
                record=record,
                job=job,
                ids=UuidGenerator(),
                resumes=tuple(to_selection_resume(document) for document in documents),
                user_answers=answers,
                url=entry.run.checkpoint.url,
                dry_run=True,
                resume=resume,
            ),
            run=entry.run,
            pause=outstanding,
        )
        entry.outcome = filled
        if resume is not None:
            self.spent.spend(resume.token)
            entry.pause = None
            entry.run = replace(entry.run, pause=None)
        await persist_application_plan(work, record=record, plan=filled.plan, ids=UuidGenerator())

    def _result(self, record: ApplicationRecord, entry: RunEntry) -> OperationOutcome:
        pause = pause_of(entry)
        return OperationOutcome(
            OperationState.NEEDS_USER_ACTION
            if pause is not None
            else OperationState.READY_FOR_REVIEW,
            {
                "application_id": str(record.id),
                "opened_browser": True,
                "browser_session_id": str(entry.run.checkpoint.session_id),
                "review_url": application_review_url(self.ui_base_url, str(record.id)),
                "interrupt_reason": pause.reason.value if pause else None,
                "field_ids": list(pause.field_ids[:100]) if pause else [],
                "approved": False,
                "submitted": False,
                "requires_human_review": True,
                "mode": record.mode.value,
            },
        )
