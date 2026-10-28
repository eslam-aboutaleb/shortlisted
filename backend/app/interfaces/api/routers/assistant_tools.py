"""Adapter from assistant capabilities to candidate-scoped existing services."""

from __future__ import annotations

from dataclasses import asdict, replace
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from fastapi import HTTPException, Request
from fastapi.encoders import jsonable_encoder

from app.application.application.read import get_owned_application
from app.application.connections.effective import EffectiveCapabilityResolver, guard_sources
from app.application.job.discovery import DiscoverJobsUseCase
from app.application.job.read import read_owned_jobs
from app.application.job.salary_comparison import CachedFX
from app.application.job.search_intent import SEARCH_FIELDS, requested_criteria, search_preferences
from app.application.settings.use_cases import get_settings
from app.domain.common.clock import SystemClock, UuidGenerator
from app.domain.common.ids import ApplicationId, CandidateId
from app.domain.connections.capability import ServiceType
from app.domain.job_search.campaign import CampaignStatus
from app.domain.ports import OperationMode
from app.interfaces.api.routers import applications, campaigns, jobs
from app.interfaces.api.routers.discovery import get_event_bus, get_fx_provider, get_sources
from app.interfaces.api.schemas.jobs import RefreshListingRequest
from app.interfaces.api.search_results import inspect_search_results


class AssistantTools:
    def __init__(self, request: Request, principal: Any, uow_factory: Any) -> None:
        self.request, self.principal, self.uow_factory = request, principal, uow_factory
        request.state.capability_uow_factory = uow_factory

    async def execute(self, name: str, args: dict[str, Any]) -> dict[str, Any]:  # noqa: PLR0911
        candidate_id = self.principal.candidate_id
        if name == "create_campaign":
            return await campaigns.create_campaign(
                campaigns.CampaignCreate.model_validate(args),
                self.request,
                principal=self.principal,
                uow=self.uow_factory(),
            )
        if name == "inspect_campaign":
            return await campaigns.inspect_campaign(
                str(args["campaign_id"]),
                principal=self.principal,
                uow=self.uow_factory(),
            )
        if name == "list_campaigns":
            return {
                "campaigns": await campaigns.list_campaigns(
                    principal=self.principal,
                    uow=self.uow_factory(),
                )
            }
        if name == "search_jobs":
            return await self._search(args)
        if name == "verify_job":
            verification = await jobs.refresh_job(
                str(args["job_id"]),
                RefreshListingRequest(eligibility_country=args.get("eligibility_country")),
                request=self.request,
                principal=self.principal,
                uow=self.uow_factory(),
            )
            if not isinstance(verification, dict):
                raise HTTPException(404, "Job not found")
            return verification
        if name == "list_jobs":
            found = await read_owned_jobs(
                candidate_id=candidate_id,
                uow=self.uow_factory(),
                search=str(args.get("search", "")),
                limit=20,
                fx=CachedFX(get_fx_provider(self.request)),
                clock=SystemClock(),
            )
            return jobs.present_job_page(found).model_dump(mode="json")
        if name == "prepare_application":
            prepared = await applications.prepare_application(
                applications.PrepareRequest(
                    job_id=str(args["job_id"]),
                    mode=OperationMode.PREPARE_ONLY,
                    idempotency_key=f"assistant:{candidate_id}:{args['job_id']}:prepare",
                ),
                request=self.request,
                principal=self.principal,
                uow=self.uow_factory(),
                ids=applications.get_ids(),
                clock=applications.get_clock(),
                registry=applications.get_run_registry(self.request),
            )
            return {"status": "prepared", **prepared.model_dump(mode="json"), "submitted": False}
        async with self.uow_factory() as uow:
            assert uow.repositories is not None
            if name == "query_answer_memory":
                profile = await uow.repositories.candidate_profiles.get(candidate_id)
                facts = await uow.repositories.career_facts.list_for_candidate(
                    candidate_id=candidate_id
                )
                return {
                    "status": "found" if profile or facts else "not_found",
                    "profile": jsonable_encoder(asdict(profile)) if profile else None,
                    "facts": [
                        {"id": str(f.id), "title": f.title, "description": f.description}
                        for f in facts
                        if f.allowed_for_application and f.evidence
                    ][:25],
                }
            if name == "get_search_preferences":
                settings = await get_settings(uow=uow, candidate_id=candidate_id)
                return settings.preferences.to_dict()
            if name == "inspect_application":
                record = await get_owned_application(
                    repository=uow.repositories.applications,
                    candidate_id=candidate_id,
                    application_id=ApplicationId(str(args["application_id"])),
                )
                if record is None:
                    raise HTTPException(status_code=404, detail="Application not found")
                return {
                    "id": str(record.id),
                    "status": record.status.value,
                    "job_id": str(record.job_id),
                }
        raise ValueError("Unsupported tool")

    async def _search(self, args: dict[str, Any]) -> dict[str, Any]:
        candidate_id = self.principal.candidate_id
        async with self.uow_factory() as uow:
            assert uow.repositories is not None
            connection = await uow.repositories.tool_connections.get(
                ServiceType.SEARCH, candidate_id=str(candidate_id)
            )
            if connection is not None and not connection.enabled:
                return {
                    "status": "blocked",
                    "sources_queried": 0,
                    "matches_found": 0,
                    "jobs": [],
                    "reason": "Search connection is disconnected",
                }
        query = str(args.get("query", "")).strip()[:300]
        if not query:
            raise ValueError("A search query is required")
        sources = get_sources(self.request)
        if not sources:
            return {
                "status": "unavailable",
                "sources_queried": 0,
                "matches_found": 0,
                "jobs": [],
                "errors": ["No configured search source"],
            }
        async with self.uow_factory() as uow:
            assert uow.repositories is not None
            settings = await get_settings(uow=uow, candidate_id=candidate_id)
            campaign = None
            if args.get("campaign_id"):
                campaign = await uow.repositories.search_campaigns.get(
                    str(args["campaign_id"]), candidate_id=CandidateId(str(candidate_id))
                )
                if any(key in args for key in SEARCH_FIELDS):
                    raise HTTPException(409, "Create a new campaign to change its search criteria")
                if campaign is None:
                    raise HTTPException(404, "Campaign not found")
                if campaign.status != CampaignStatus.ACTIVE:
                    return {"status": "blocked", "reason": "Campaign is not active", "jobs": []}
                sources = tuple(
                    source for source in sources if source.name in campaign.source_names
                )
                if not sources:
                    return {
                        "status": "unavailable",
                        "reason": "Campaign sources are unavailable",
                        "jobs": [],
                    }
            requested = requested_criteria(args)
            effective = (
                campaign.preferences
                if campaign
                else search_preferences(settings.preferences, query=query, criteria=args)
            )
            country = campaign.eligibility_country if campaign else args.get("eligibility_country")
            if effective.limits.discover == 0:
                return {
                    "status": "blocked",
                    "reason": "Your saved discovery limit is zero",
                    "sources_queried": 0,
                    "matches_found": 0,
                    "jobs": [],
                }
            preferences = replace(
                effective,
                eligibility_country=country or effective.eligibility_country,
                limits=replace(
                    effective.limits,
                    discover=min(effective.limits.discover, 10),
                    shortlist=min(effective.limits.shortlist, 10),
                    prepare=min(effective.limits.prepare, 1),
                    submit=min(effective.limits.submit, 1),
                ),
            )
            run_key = f"assistant:{candidate_id}:{uuid4()}"
            sources = sources[:5]
            summary = await DiscoverJobsUseCase(
                sources=guard_sources(
                    sources, EffectiveCapabilityResolver(self.uow_factory, str(candidate_id))
                ),
                fx_provider=get_fx_provider(self.request),
                event_bus=get_event_bus(self.request),
                search_run_store=uow.repositories.search_runs,
                search_matrix_store=uow.repositories.search_matrix,
                job_store=uow.repositories.job_store,
                clock=SystemClock(),
                id_generator=UuidGenerator(),
                source_timeout_seconds=5,
                source_budget_seconds=12,
            ).execute(
                candidate_id=CandidateId(str(candidate_id)),
                preferences=preferences,
                run_key=run_key,
            )
            if campaign is not None:
                checkpointed = await uow.repositories.search_campaigns.save(
                    replace(campaign, last_run_key=run_key, updated_at=datetime.now(UTC)),
                    expected_revision=campaign.revision,
                )
                if not checkpointed:
                    # A pause/cancel from another transaction wins. Results
                    # can still be inspected, but no state is resurrected.
                    campaign = await uow.repositories.search_campaigns.get(
                        campaign.id, candidate_id=CandidateId(str(candidate_id))
                    )
            # Keep the ingested jobs and completed search checkpoint even if
            # a later verification/provider operation cannot finish.
            await uow.commit()
            found, excluded = await inspect_search_results(
                summary.candidates or summary.shortlist,
                preferences=preferences,
                country=country,
                candidate_id=CandidateId(str(candidate_id)),
                request=self.request,
                uow=uow,
            )
            await uow.commit()
        return {
            "status": "partial"
            if summary.sources_skipped
            or any(job["verification"]["listing"] != "refreshed" for job in [*found, *excluded])
            else ("completed" if summary.sources_queried else "unavailable"),
            "run_key": summary.run_key,
            "source_health": dict(summary.source_health),
            "campaign_id": campaign.id if campaign else None,
            "eligibility_country": country,
            "query_plan": {"requested": requested, "effective_preferences": preferences.to_dict()},
            "sources_queried": len(summary.sources_queried),
            "sources_unavailable": list(summary.sources_unavailable),
            "matches_found": len(found),
            "jobs": found,
            "excluded_jobs": excluded,
            "errors": [{"source": name, "status": "failed"} for name in summary.sources_skipped],
            "note": (
                "Listings retain detail verification and ordering reasons. Geographic hiring, "
                "salary and personal work authorization are separate checks. Query order is not "
                "a personal fit score. Unknown checks remain unknown; no application was submitted."
            ),
        }
