"""Durable discovery handlers reuse the shared owned discovery and refresh services."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.application.capabilities.delivery import OperationContext, OperationHandler
from app.application.capabilities.external import ErrorCode, ToolError, truncate_text
from app.application.capabilities.reads import public_job
from app.application.connections.effective import EffectiveCapability, guard_sources
from app.application.job.refresh import refresh_owned_listings
from app.application.job.search_workflow import search_owned_jobs
from app.domain.common.ids import CandidateId, JobId
from app.domain.connections.capability import ServiceType
from app.domain.job.remote_eligibility import ISO_COUNTRIES
from app.domain.ports import EventBus, FXRateProvider, JobSource, UnitOfWork


@dataclass
class OperationCapabilityResolver:
    context: OperationContext

    async def resolve(
        self,
        service: ServiceType,
        *,
        configured: bool,
        provider_id: str | None = None,
        required_scope: str | None = None,
    ) -> EffectiveCapability:
        # This additional wrapper checks operation cancellation. The shared
        # search workflow applies the account/provider resolver separately.
        del provider_id, required_scope
        if service is not ServiceType.SEARCH:
            return EffectiveCapability(False, configured, False, False, "Unsupported operation")
        await self.context.check_cancelled()
        return EffectiveCapability(True, configured, True, configured, None)


@dataclass
class DiscoveryCommands:
    uow_factory: Callable[[], UnitOfWork]
    sources: tuple[JobSource, ...]
    fx: FXRateProvider
    events: EventBus

    def handlers(self) -> dict[str, OperationHandler]:
        return {"search_jobs": self.search, "verify_job": self.verify}

    async def search(self, context: OperationContext) -> dict[str, Any]:
        await context.check_cancelled()
        country = context.record.arguments.get("eligibility_country")
        if country and country not in ISO_COUNTRIES:
            raise ToolError(ErrorCode.INVALID_ARGUMENTS, "Choose an ISO residence country.")
        run_key = f"mcp:{context.record.id}"
        await context.checkpoint({"run_key": run_key, "phase": "discovery"})
        result = await search_owned_jobs(
            candidate_id=CandidateId(context.record.principal),
            args=context.record.arguments,
            uow_factory=self.uow_factory,
            sources=guard_sources(self.sources, OperationCapabilityResolver(context)),
            fx=self.fx,
            events=self.events,
            run_key=run_key,
        )
        await context.check_cancelled()
        jobs = []
        async with self.uow_factory() as uow:
            for item in result.get("jobs", [])[:10]:
                record = await uow.repositories.jobs.get(
                    JobId(str(item["id"])), candidate_id=CandidateId(context.record.principal)
                )
                if record is None:
                    continue
                applied = await uow.repositories.applications.has_confirmed_submission(
                    candidate_id=CandidateId(context.record.principal),
                    job_id=record.id,
                )
                jobs.append(
                    {
                        **public_job(record),
                        "verification": item["verification"],
                        "ranking": item["ranking"],
                        "evidence_excerpt": truncate_text(
                            item.get("evidence", {}).get("excerpt"), 1000
                        )[0],
                        "already_seen": record.discovered_at < context.record.created_at,
                        "already_applied": applied,
                    }
                )
        return {
            "status": result["status"],
            "run_key": run_key,
            "jobs": jobs,
            "sources_queried": result.get("sources_queried", 0),
            "matches_found": len(jobs),
            "errors": result.get("errors", [])[:5],
            "untrusted_fields": ["jobs"],
            "submitted": False,
        }

    async def verify(self, context: OperationContext) -> dict[str, Any]:
        await context.check_cancelled()
        country = context.record.arguments.get("eligibility_country")
        if country and country not in ISO_COUNTRIES:
            raise ToolError(ErrorCode.INVALID_ARGUMENTS, "Choose an ISO residence country.")
        owner = CandidateId(context.record.principal)
        async with self.uow_factory() as uow:
            record = await uow.repositories.jobs.get(
                JobId(context.record.arguments["job_id"]),
                candidate_id=owner,
            )
            if record is None:
                raise ToolError(ErrorCode.NOT_FOUND, "No such job.")
            await context.checkpoint({"job_id": str(record.id), "phase": "verification"})
            refreshed = (
                await refresh_owned_listings(
                    [record],
                    sources=guard_sources(self.sources, OperationCapabilityResolver(context)),
                    uow_factory=self.uow_factory,
                    uow=uow,
                    country=country,
                )
            )[0]
            await uow.commit()
        evidence = refreshed.raw_source_data.get("agent_listing_evidence", {})
        return {
            "job": public_job(refreshed),
            "verification": {
                key: evidence.get(key) for key in ["state", "checked_at", "availability", "source"]
            },
            "geographic_eligibility": evidence.get("geographic_eligibility"),
            "untrusted_fields": ["job.title", "job.company"],
        }
