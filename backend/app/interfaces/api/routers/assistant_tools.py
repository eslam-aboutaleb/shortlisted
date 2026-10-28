"""Adapter from assistant capabilities to candidate-scoped existing services."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any
from uuid import uuid4

from fastapi import HTTPException, Request
from fastapi.encoders import jsonable_encoder

from app.application.application.read import get_owned_application
from app.application.capabilities.external import ErrorCode, ToolError
from app.application.job.campaign_management import (
    create_owned_campaign,
    inspect_owned_campaign,
    list_owned_campaigns,
)
from app.application.job.read import read_owned_jobs
from app.application.job.salary_comparison import CachedFX
from app.application.job.search_workflow import search_owned_jobs
from app.application.settings.use_cases import get_settings
from app.domain.common.clock import SystemClock
from app.domain.common.ids import ApplicationId
from app.domain.ports import OperationMode
from app.interfaces.api.routers import applications, campaigns, jobs
from app.interfaces.api.routers.discovery import get_event_bus, get_fx_provider, get_sources
from app.interfaces.api.schemas.jobs import RefreshListingRequest


class AssistantTools:
    def __init__(self, request: Request, principal: Any, uow_factory: Any) -> None:
        self.request, self.principal, self.uow_factory = request, principal, uow_factory
        request.state.capability_uow_factory = uow_factory

    async def execute(self, name: str, args: dict[str, Any]) -> dict[str, Any]:  # noqa: PLR0911
        candidate_id = self.principal.candidate_id
        if name in {"create_campaign", "list_campaigns", "inspect_campaign"}:
            return await self._campaign(name, args)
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

    async def _campaign(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        owner = self.principal.candidate_id
        try:
            if name == "create_campaign":
                body = campaigns.CampaignCreate.model_validate(args)
                record = await create_owned_campaign(
                    uow=self.uow_factory(),
                    candidate_id=owner,
                    campaign_id=str(uuid4()),
                    query=body.query,
                    criteria=body.model_dump(mode="json", exclude_none=True),
                    available_sources=tuple(source.name for source in get_sources(self.request)),
                )
                return campaigns.response(record)
            if name == "list_campaigns":
                return {
                    "campaigns": [
                        campaigns.response(record)
                        for record in await list_owned_campaigns(
                            uow=self.uow_factory(),
                            candidate_id=owner,
                        )
                    ]
                }
            return campaigns.response(
                await inspect_owned_campaign(
                    uow=self.uow_factory(),
                    candidate_id=owner,
                    campaign_id=str(args["campaign_id"]),
                )
            )
        except ToolError as exc:
            raise HTTPException(
                404 if exc.code is ErrorCode.NOT_FOUND else 422, exc.message
            ) from exc

    async def _search(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            return await search_owned_jobs(
                candidate_id=self.principal.candidate_id,
                args=args,
                uow_factory=self.uow_factory,
                sources=get_sources(self.request),
                fx=get_fx_provider(self.request),
                events=get_event_bus(self.request),
            )
        except ToolError as exc:
            raise HTTPException(
                404 if exc.code is ErrorCode.NOT_FOUND else 409, exc.message
            ) from exc
