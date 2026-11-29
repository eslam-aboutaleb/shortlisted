"""Durable resume assistance; original documents and claims gates remain authoritative."""

from collections.abc import Callable
from typing import Any

from app.application.capabilities.delivery import OperationContext, OperationHandler
from app.application.capabilities.external import ErrorCode, ToolError
from app.application.capabilities.model import OperationModel
from app.application.connections.effective import require_service
from app.application.resume.rating import rate_resume_for_job
from app.application.resume.render import AtsArtifactValidator, ResumeRenderer
from app.application.resume.tailor_for_job import (
    tailor_resume_for_job,
    tailor_resume_with_operations,
)
from app.domain.common.errors import BlockedError, PermanentError
from app.domain.common.ids import CandidateId, JobId, ResumeId
from app.domain.connections.capability import ServiceType
from app.domain.ports import LLMProvider, Storage, UnitOfWork


class ResumeCommands:
    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        llm: LLMProvider | None,
        storage: Storage,
        renderer: ResumeRenderer,
        validator: AtsArtifactValidator,
    ) -> None:
        self.uow_factory, self.llm = uow_factory, llm
        self.storage, self.renderer, self.validator = storage, renderer, validator

    def handlers(self) -> dict[str, OperationHandler]:
        return {
            "rate_resume": self.rate,
            "tailor_resume": self.tailor,
            "submit_tailoring": self.submit_tailoring,
        }

    async def _ready(self, context: OperationContext) -> LLMProvider:
        await context.check_cancelled()
        async with self.uow_factory() as uow:
            await require_service(uow, context.record.principal, ServiceType.MODELS)
            resume = await uow.repositories.resumes.get(
                ResumeId(context.record.arguments["resume_id"]),
                candidate_id=CandidateId(context.record.principal),
            )
            job = await uow.repositories.jobs.get(
                JobId(context.record.arguments["job_id"]),
                candidate_id=CandidateId(context.record.principal),
            )
            if resume is None or job is None:
                raise ToolError(ErrorCode.NOT_FOUND, "The owned resume or job was not found.")
        if self.llm is None:
            raise ToolError(
                ErrorCode.UNAVAILABLE, "Resume assistance requires a configured model provider."
            )
        await context.checkpoint(
            {
                "resume_id": context.record.arguments["resume_id"],
                "job_id": context.record.arguments["job_id"],
                "phase": context.record.tool,
            }
        )
        return OperationModel(self.llm, context, self.uow_factory)

    async def rate(self, context: OperationContext) -> dict[str, Any]:
        try:
            llm = await self._ready(context)
            async with self.uow_factory() as uow:
                rating = await rate_resume_for_job(
                    uow=uow,
                    llm=llm,
                    candidate_id=CandidateId(context.record.principal),
                    resume_id=ResumeId(context.record.arguments["resume_id"]),
                    job_id=JobId(context.record.arguments["job_id"]),
                )
            await context.check_cancelled()
        except (BlockedError, PermanentError) as exc:
            raise ToolError(
                ErrorCode.POLICY_BLOCKED, "Resume evidence or model policy refused the assessment."
            ) from exc
        return {
            "resume_id": rating.resume_id,
            "job_id": rating.job_id,
            "score": rating.score,
            "required_coverage": rating.required_coverage,
            "preferred_coverage": rating.preferred_coverage,
            "requirements": [
                {"id": item.id, "status": item.status} for item in rating.requirements[:100]
            ],
            "original_unchanged": True,
        }

    async def tailor(self, context: OperationContext) -> dict[str, Any]:
        try:
            llm = await self._ready(context)
            async with self.uow_factory() as uow:
                result = await tailor_resume_for_job(
                    uow=uow,
                    llm=llm,
                    storage=self.storage,
                    renderer=self.renderer,
                    ats_validator=self.validator,
                    candidate_id=CandidateId(context.record.principal),
                    resume_id=ResumeId(context.record.arguments["resume_id"]),
                    job_id=JobId(context.record.arguments["job_id"]),
                    instructions=str(context.record.arguments.get("instructions", "")),
                )
        except (BlockedError, PermanentError) as exc:
            raise ToolError(
                ErrorCode.POLICY_BLOCKED,
                "Evidence or artifact validation refused tailoring; the original is unchanged.",
            ) from exc
        artifact = {
            "resume_id": str(result.resume.id),
            "version_id": result.version_id,
            "parent_resume_id": str(result.resume.parent_resume_id),
            "kind": result.resume.kind.value,
            "access": "Authenticated owner access through the existing resume API and web UI.",
            "retention": "Retained until candidate deletion; owner access ends on deletion.",
        }
        await context.checkpoint({"artifact": artifact, "phase": "artifact_saved"})
        return {"artifact": artifact, "original_unchanged": True}

    async def submit_tailoring(self, context: OperationContext) -> dict[str, Any]:
        """Save a one-job CV from the host agent's operations; no model runs here."""
        await context.check_cancelled()
        arguments = context.record.arguments
        try:
            async with self.uow_factory() as uow:
                result = await tailor_resume_with_operations(
                    uow=uow,
                    storage=self.storage,
                    renderer=self.renderer,
                    ats_validator=self.validator,
                    candidate_id=CandidateId(context.record.principal),
                    resume_id=ResumeId(arguments["resume_id"]),
                    job_id=JobId(arguments["job_id"]),
                    raw_operations=arguments.get("operations"),
                    deterministic=bool(arguments.get("deterministic", False)),
                )
        except (BlockedError, PermanentError) as exc:
            raise ToolError(
                ErrorCode.POLICY_BLOCKED,
                f"Tailoring refused, the original is unchanged: {exc}",
            ) from exc
        artifact = {
            "resume_id": str(result.resume.id),
            "version_id": result.version_id,
            "parent_resume_id": str(result.resume.parent_resume_id),
            "kind": result.resume.kind.value,
            "access": "Authenticated owner access through the existing resume API and web UI.",
        }
        await context.checkpoint({"artifact": artifact, "phase": "artifact_saved"})
        return {"artifact": artifact, "original_unchanged": True, "evaluated_by": "host_agent"}
