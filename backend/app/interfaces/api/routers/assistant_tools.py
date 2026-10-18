"""Adapter from assistant capabilities to candidate-scoped existing services."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from fastapi import HTTPException, Request

from app.application.settings.use_cases import get_settings
from app.domain.ports import JobQuery, OperationMode
from app.interfaces.api.routers import applications, jobs
from app.interfaces.api.routers.discovery import get_sources


class AssistantTools:
    def __init__(self, request: Request, principal: Any, uow_factory: Any) -> None:
        self.request, self.principal, self.uow_factory = request, principal, uow_factory

    async def execute(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        candidate_id = self.principal.candidate_id
        if name == "search_jobs":
            query = str(args.get("query", "")).strip()[:300]
            if not query:
                raise ValueError("A search query is required")
            found: list[dict[str, Any]] = []
            errors: list[dict[str, str]] = []
            searched = 0
            for source in get_sources(self.request)[:5]:
                if not await source.is_configured():
                    continue
                searched += 1
                try:
                    results = await source.search(JobQuery(keywords=(query,), limit=5))
                    found.extend(
                        {
                            "title": x.title,
                            "company": x.company_raw,
                            "url": x.url,
                            "location": x.location_raw,
                            "remote": x.remote,
                            "eligibility": "unverified",
                        }
                        for x in results[:5]
                    )
                except Exception as exc:
                    errors.append({"source": source.name, "error_type": type(exc).__name__})
            return {
                "status": "completed" if searched else "unavailable",
                "sources_queried": searched,
                "matches_found": len(found),
                "jobs": found,
                "errors": errors,
                "note": "Search results are unverified; no application was created or submitted.",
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
