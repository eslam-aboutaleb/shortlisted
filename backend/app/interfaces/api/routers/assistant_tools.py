"""Adapter from assistant capabilities to candidate-scoped existing services."""

from __future__ import annotations

from dataclasses import asdict, replace
from typing import Any
from uuid import uuid4

from fastapi import HTTPException, Request

from app.application.job.discovery import DiscoverJobsUseCase
from app.application.settings.use_cases import get_settings
from app.domain.common.clock import SystemClock, UuidGenerator
from app.domain.common.ids import CandidateId
from app.domain.connections.capability import ServiceType
from app.domain.job_search.preferences import SearchLimits
from app.domain.ports import OperationMode
from app.interfaces.api.routers import applications, jobs
from app.interfaces.api.routers.discovery import get_event_bus, get_fx_provider, get_sources


class AssistantTools:
    def __init__(self, request: Request, principal: Any, uow_factory: Any) -> None:
        self.request, self.principal, self.uow_factory = request, principal, uow_factory

    async def execute(self, name: str, args: dict[str, Any]) -> dict[str, Any]:  # noqa: PLR0911
        candidate_id = self.principal.candidate_id
        if name == "search_jobs":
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
            sources = tuple(
                [source for source in get_sources(self.request)[:5] if await source.is_configured()]
            )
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
                preferences = replace(
                    settings.preferences,
                    included_roles=(query,),
                    locations=(),
                    limits=SearchLimits(discover=10, shortlist=10, prepare=1, submit=1),
                )
                summary = await DiscoverJobsUseCase(
                    sources=sources,
                    fx_provider=get_fx_provider(self.request),
                    event_bus=get_event_bus(self.request),
                    search_run_store=uow.repositories.search_runs,
                    search_matrix_store=uow.repositories.search_matrix,
                    job_store=uow.repositories.job_store,
                    clock=SystemClock(),
                    id_generator=UuidGenerator(),
                ).execute(
                    candidate_id=CandidateId(str(candidate_id)),
                    preferences=preferences,
                    run_key=f"assistant:{candidate_id}:{uuid4()}",
                )
                found: list[dict[str, Any]] = []
                for job in summary.shortlist:
                    found.append(
                        {
                            "id": str(job.id),
                            "title": job.title,
                            "company": job.company,
                            "url": job.job_url,
                            "location": list(job.location),
                            "eligibility": "unknown",
                            "salary": job.salary.to_dict() if job.salary else None,
                            "evidence": {"url": job.job_url, "excerpt": job.description[:1000]},
                        }
                    )
                await uow.commit()
            return {
                "status": "partial" if summary.sources_skipped else "completed",
                "run_key": summary.run_key,
                "sources_queried": len(sources),
                "matches_found": len(found),
                "jobs": found,
                "errors": [
                    {"source": name, "status": "failed"} for name in summary.sources_skipped
                ],
                "note": (
                    "Persisted listings retain source evidence. Eligibility and liveness "
                    "remain unverified; no application was submitted."
                ),
            }
        if name == "list_jobs":
            result = await jobs.list_jobs(
                principal=self.principal,
                uow=self.uow_factory(),
                search=str(args.get("search", "")),
                limit=20,
            )
            return result.model_dump(mode="json")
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
                    "profile": asdict(profile) if profile else None,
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
                record = await applications._record(uow, candidate_id, str(args["application_id"]))
                if record is None:
                    raise HTTPException(status_code=404, detail="Application not found")
                return {
                    "id": str(record.id),
                    "status": record.status.value,
                    "job_id": str(record.job_id),
                }
        raise ValueError("Unsupported tool")
