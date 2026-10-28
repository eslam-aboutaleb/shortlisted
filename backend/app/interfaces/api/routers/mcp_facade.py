"""Authenticated facade for the local MCP launcher (Release A: scoped reads).

This is not a route proxy: only operations registered in the external catalog
can run, grants are re-read from settings on every request, and failures are
reduced to stable error codes. Disabled by default; a disabled facade answers
404 so its existence is not advertised.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.application.capabilities.external import (
    MAX_TEXT_CHARS,
    ErrorCode,
    ExternalDispatcher,
    ToolError,
    ToolHandler,
    truncate_text,
)
from app.application.settings.use_cases import get_settings
from app.domain.common.errors import PermanentError
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.routers import applications, jobs
from app.interfaces.api.routers.deps import Depends_principal

router = APIRouter(prefix="/mcp/v1", tags=["mcp"])

_APPLICATION_FIELDS = (
    "id", "job_id", "status", "stage", "job_title", "company", "blocked_reason",
    "next_action", "created_at", "updated_at", "submitted_at",
)  # fmt: skip
_LIST_FIELDS = (
    "id", "title", "company", "source", "url", "status", "remote_type", "location",
    "posted_at", "discovered_at", "fit_score",
)  # fmt: skip


class ToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid")

    arguments: dict[str, Any] = Field(default_factory=dict)


def _scopes(request: Request) -> list[str]:
    config = request.app.state.settings.mcp_server
    return list(config.scopes) if config.enabled and config.read_enabled else []


def _require_enabled(request: Request) -> None:
    if not request.app.state.settings.mcp_server.enabled:
        raise HTTPException(status_code=404, detail="Not Found")


def _build_dispatcher(request: Request, principal: Any) -> ExternalDispatcher:
    override: dict[str, ToolHandler] | None = getattr(
        request.app.state, "mcp_handlers_override", None
    )
    handlers = (
        override if override is not None else _job_handlers(request=request, principal=principal)
    )
    return ExternalDispatcher(granted_scopes=lambda: _scopes(request), handlers=handlers)


def _job_handlers(*, request: Request, principal: Any) -> dict[str, ToolHandler]:
    async def list_jobs(args: dict[str, Any]) -> dict[str, Any]:
        try:
            result = await jobs.list_jobs(
                request=request,
                principal=principal,
                uow=SqlAlchemyUnitOfWork(),
                search=str(args.get("search") or "") or None,
                cursor=args.get("cursor"),
                limit=int(args.get("limit", 20)),
            )
        except PermanentError as exc:
            raise ToolError(
                ErrorCode.INVALID_ARGUMENTS, "The cursor or filters are invalid."
            ) from exc
        page = result.model_dump(mode="json")
        return {
            "jobs": [{key: item.get(key) for key in _LIST_FIELDS} for item in page["items"]],
            "next_cursor": page["next_cursor"],
            "has_more": page["has_more"],
        }

    async def get_job(args: dict[str, Any]) -> dict[str, Any]:
        result = await jobs.get_job(
            str(args["job_id"]), request=request, principal=principal, uow=SqlAlchemyUnitOfWork()
        )
        if not hasattr(result, "model_dump"):  # the route's 404 response
            raise ToolError(ErrorCode.NOT_FOUND, "No such job.")
        detail = result.model_dump(mode="json")
        description, clipped = truncate_text(detail.get("description_text"))
        job = {key: detail.get(key) for key in _LIST_FIELDS}
        job.update(
            description_text=description,
            requirements=[truncate_text(r, 500)[0] for r in detail.get("requirements", [])[:50]],
            skills=[truncate_text(s, 100)[0] for s in detail.get("skills", [])[:50]],
        )
        return {
            "job": job,
            "untrusted_fields": ["description_text", "requirements", "skills", "title", "company"],
            "truncated": clipped,
            "max_text_chars": MAX_TEXT_CHARS,
        }

    async def get_search_preferences(_: dict[str, Any]) -> dict[str, Any]:
        async with SqlAlchemyUnitOfWork() as uow:
            result = await get_settings(uow=uow, candidate_id=principal.candidate_id)
        return {"preferences": result.preferences.to_dict()}

    async def get_profile(args: dict[str, Any]) -> dict[str, Any]:
        limit = int(args.get("limit", 25))
        async with SqlAlchemyUnitOfWork() as uow:
            assert uow.repositories is not None
            facts = await uow.repositories.career_facts.list_for_candidate(
                candidate_id=principal.candidate_id
            )
        # Only evidence-backed facts the candidate approved for applications.
        usable = [f for f in facts if f.allowed_for_application and f.evidence]
        return {
            "facts": [
                {
                    "id": str(f.id),
                    "title": truncate_text(f.title, 200)[0],
                    "description": truncate_text(f.description, 1000)[0],
                }
                for f in usable[:limit]
            ],
            "has_more": len(usable) > limit,
        }

    async def list_applications(args: dict[str, Any]) -> dict[str, Any]:
        try:
            result = await applications.list_applications(
                principal=principal,
                uow=SqlAlchemyUnitOfWork(),
                cursor=args.get("cursor"),
                limit=int(args.get("limit", 20)),
            )
        except PermanentError as exc:
            raise ToolError(ErrorCode.INVALID_ARGUMENTS, "The cursor is invalid.") from exc
        page = result.model_dump(mode="json")
        return {
            "applications": [
                {key: item.get(key) for key in _APPLICATION_FIELDS} for item in page["items"]
            ],
            "next_cursor": page["next_cursor"],
            "has_more": page["has_more"],
        }

    async def inspect_application(args: dict[str, Any]) -> dict[str, Any]:
        async with SqlAlchemyUnitOfWork() as uow:
            record = await applications._record(
                uow, principal.candidate_id, str(args["application_id"])
            )
        if record is None:
            raise ToolError(ErrorCode.NOT_FOUND, "No such application.")
        return {
            "id": str(record.id),
            "job_id": str(record.job_id),
            "status": record.status.value,
        }

    return {
        "list_jobs": list_jobs,
        "get_job": get_job,
        "get_search_preferences": get_search_preferences,
        "get_profile": get_profile,
        "list_applications": list_applications,
        "inspect_application": inspect_application,
    }


@router.get("/tools", summary="Tools visible to this connection")
async def list_tools(request: Request, principal: Any = Depends_principal) -> dict[str, Any]:
    _require_enabled(request)
    dispatcher = _build_dispatcher(request, principal)
    return {"tools": [tool.descriptor() for tool in dispatcher.visible_tools()]}


@router.post("/tools/{name}", summary="Run one registered tool")
async def call_tool(
    name: str, body: ToolCall, request: Request, principal: Any = Depends_principal
) -> dict[str, Any]:
    _require_enabled(request)
    return await _build_dispatcher(request, principal).call(name, body.arguments)
