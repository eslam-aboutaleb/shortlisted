"""Prepare a reviewable owned application without exposing approval or submission."""

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from app.application.application.prepare_owned import prepare_owned_application
from app.application.capabilities.delivery import (
    OperationContext,
    OperationHandler,
    OperationOutcome,
)
from app.application.capabilities.discovery import OperationCapabilityResolver
from app.application.capabilities.external import ErrorCode, ToolError
from app.application.capabilities.operations import OperationState
from app.application.capabilities.reads import application_review_url
from app.application.connections.effective import guard_sources
from app.application.job.refresh import refresh_owned_listings
from app.domain.common.clock import SystemClock, UuidGenerator
from app.domain.common.errors import NeedsUserActionError, PermanentError
from app.domain.common.ids import ApplicationId, CandidateId, JobId, ResumeId
from app.domain.job.job import Job
from app.domain.ports import JobRecord, JobSource, UnitOfWork

PrepareEngineFactory = Callable[[UnitOfWork, Job, CandidateId, OperationContext], Awaitable[Any]]


class PreparationCommands:
    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        engine_factory: PrepareEngineFactory,
        sources: tuple[JobSource, ...],
        ui_base_url: str,
    ) -> None:
        self.uow_factory, self.engine_factory = uow_factory, engine_factory
        self.sources, self.ui_base_url = sources, ui_base_url

    def handlers(self) -> dict[str, OperationHandler]:
        return {"prepare_application": self.prepare}

    async def prepare(self, context: OperationContext) -> OperationOutcome:
        await context.check_cancelled()
        args = context.record.arguments
        owner = CandidateId(context.record.principal)
        identity = ApplicationId(
            str(uuid5(NAMESPACE_URL, f"job-agent-prepare:{context.record.id}"))
        )
        await context.checkpoint(
            {"application_id": str(identity), "phase": "preparing", "opened_browser": False}
        )

        async def engine(work: UnitOfWork, job: Job, candidate: CandidateId) -> Any:
            await context.check_cancelled()
            return await self.engine_factory(work, job, candidate, context)

        async def refresh(record: JobRecord, work: UnitOfWork) -> JobRecord:
            await context.check_cancelled()
            country = (
                record.raw_source_data.get("agent_listing_evidence", {})
                .get("geographic_eligibility", {})
                .get("country")
            )
            return (
                await refresh_owned_listings(
                    [record],
                    sources=guard_sources(self.sources, OperationCapabilityResolver(context)),
                    uow_factory=self.uow_factory,
                    uow=work,
                    country=country,
                )
            )[0]

        try:
            result = await prepare_owned_application(
                uow=self.uow_factory(),
                candidate_id=owner,
                job_id=JobId(args["job_id"]),
                application_id=identity,
                idempotency_key=f"mcp:{context.record.id}",
                ids=UuidGenerator(),
                clock=SystemClock(),
                engine_factory=engine,
                refresh=refresh,
                resume_id=ResumeId(args["resume_id"]) if args.get("resume_id") else None,
            )
        except NeedsUserActionError as exc:
            raise ToolError(
                ErrorCode.USER_ACTION_REQUIRED,
                "Review the current listing and saved exclusions before preparation.",
            ) from exc
        except PermanentError as exc:
            raise ToolError(
                ErrorCode.POLICY_BLOCKED, "The owned application could not be prepared safely."
            ) from exc
        data = {
            "application_id": str(result.record.id),
            "job_id": str(result.record.job_id),
            "resume_id": args.get("resume_id"),
            "review_url": application_review_url(self.ui_base_url, str(result.record.id)),
            "opened_browser": False,
            "approved": False,
            "submitted": False,
            "requires_human_review": True,
            "form_inspected": False,
            "note": "Questions were not inspected. Review documents and continue in the web UI.",
        }
        await context.checkpoint(data)
        return OperationOutcome(OperationState.READY_FOR_REVIEW, data)
