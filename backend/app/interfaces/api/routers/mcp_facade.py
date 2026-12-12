"""Authenticated facade for the local MCP launcher (Release A: scoped reads).

This is not a route proxy: only operations registered in the external catalog
can run, grants are re-read from settings on every request, and failures are
reduced to stable error codes. Disabled by default; a disabled facade answers
404 so its existence is not advertised.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.application.answers.host_answers import prepare_answer_task, record_answers
from app.application.answers.records import restored_review_origin
from app.application.application.interrupts import HmacTokenSigner
from app.application.application.read import get_owned_application, read_owned_applications
from app.application.capabilities.apply_route import apply_route
from app.application.capabilities.campaigns import list_external_campaigns, public_campaign
from app.application.capabilities.external import (
    ErrorCode,
    ExternalDispatcher,
    ToolError,
    ToolHandler,
)
from app.application.capabilities.importing import import_job
from app.application.capabilities.operations import OperationService
from app.application.capabilities.reads import (
    get_external_job,
    get_external_profile,
    list_external_jobs,
    public_application,
)
from app.application.capabilities.screening import DEFAULT_MIN_COVERAGE, screen_jobs
from app.application.confirmation import check as confirmation_check
from app.application.job.campaign_management import inspect_owned_campaign
from app.application.matching.host_fit import (
    DEFAULT_BATCH,
    prepare_fit_review,
    record_fit_review,
)
from app.application.resume.rating import prepare_host_rating, record_host_rating
from app.application.resume.tailor_for_job import prepare_host_tailoring
from app.application.settings.use_cases import get_settings
from app.domain.application_answer.answer_bank import AnswerBank
from app.domain.common.clock import SystemClock, UuidGenerator
from app.domain.common.errors import PermanentError, TransientError
from app.domain.common.ids import ApplicationId, CandidateId, JobId, ResumeId
from app.domain.job.user_decision import DECISION_KINDS
from app.domain.ports import JobSource
from app.infrastructure.composition import build_mail_search
from app.infrastructure.db.engine import get_session_factory
from app.infrastructure.db.repositories.sql.answer_bank import SqlAnswerBankRepository
from app.infrastructure.db.repositories.sql.capability_operations import SqlOperationStore
from app.infrastructure.db.repositories.sql.user_decision import (
    SqlUserDecisionRepository,
)
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.provider_registry import provider_availability
from app.interfaces.api.routers.answer_bank import UnavailableEmbeddings
from app.interfaces.api.routers.deps import Depends_principal
from app.interfaces.mcp import apply as apply_tools

router = APIRouter(prefix="/mcp/v1", tags=["mcp"])


def _application_id(args: dict[str, Any]) -> ApplicationId:
    """A malformed id can never name an application: not_found, not an internal error."""
    raw = str(args.get("application_id", ""))
    try:
        UUID(raw)
    except ValueError as exc:
        raise ToolError(ErrorCode.NOT_FOUND, "No such application.") from exc
    return ApplicationId(raw)


def get_uow() -> SqlAlchemyUnitOfWork:
    return SqlAlchemyUnitOfWork()


def get_operation_store() -> SqlOperationStore:
    return SqlOperationStore(get_session_factory())


def _operation_store(request: Request) -> SqlOperationStore:
    factory = request.app.dependency_overrides.get(get_operation_store, get_operation_store)
    store: SqlOperationStore = factory()
    return store


def _operations(request: Request) -> OperationService:
    return OperationService(_operation_store(request))


def _uow(request: Request) -> SqlAlchemyUnitOfWork:
    factory: Callable[[], SqlAlchemyUnitOfWork] = request.app.dependency_overrides.get(
        get_uow, get_uow
    )
    return factory()


class ToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid")

    arguments: dict[str, Any] = Field(default_factory=dict)


async def _refresh_scope_overrides(request: Request) -> None:
    """Load the dashboard's scope switches for this request, when a SQL store exists."""
    from app.infrastructure.db.runtime_options import load_overrides

    try:
        async with _uow(request) as uow:
            repositories = uow.repositories
            assert repositories is not None
            request.state.option_overrides = await load_overrides(repositories.settings)
    except Exception:
        request.state.option_overrides = {}


def _scopes(request: Request) -> list[str]:
    from app.infrastructure.db.runtime_options import effective_scopes

    config = request.app.state.settings.mcp_server
    if not config.enabled:
        return []
    overrides = getattr(request.state, "option_overrides", None) or {}
    return [
        scope
        for scope in effective_scopes(
            list(config.scopes),
            overrides,
            autopilot_enabled=request.app.state.settings.autopilot.enabled,
        )
        if (config.read_enabled or not scope.endswith(":read"))
        and (config.discovery_enabled or scope not in {"discovery:write", "campaigns:write"})
        and (
            config.preparation_enabled
            or scope not in {"resumes:write", "resumes:evaluate", "applications:prepare"}
        )
        and (config.browser_enabled or scope != "browser:write")
    ]


def _require_enabled(request: Request) -> None:
    if not request.app.state.settings.mcp_server.enabled:
        raise HTTPException(status_code=404, detail="Not Found")


def _build_dispatcher(
    request: Request,
    principal: Any,
    *,
    granted_scopes: Callable[[], list[str]] | None = None,
    authority: dict[str, Any] | None = None,
) -> ExternalDispatcher:
    override: dict[str, ToolHandler] | None = getattr(
        request.app.state, "mcp_handlers_override", None
    )
    handlers = (
        override
        if override is not None
        else _job_handlers(request=request, principal=principal, authority=authority)
    )
    availability = provider_availability(
        request, str(principal.candidate_id), lambda: _uow(request)
    )
    return ExternalDispatcher(
        granted_scopes=granted_scopes or (lambda: _scopes(request)),
        handlers=handlers,
        is_available=availability.can_use_tool,
        unavailable_reason=availability.unavailable_reason,
    )


def _apply_sync_handlers(*, request: Request, principal: Any) -> dict[str, ToolHandler]:
    """The deterministic apply path's synchronous tools.

    These four never queue: they read or nudge state the API process already
    holds - persisted answers, the run registry - so their answers come back
    in the same call. The two that drive a browser (open, submit) queue like
    every other browser operation.
    """

    async def list_application_answers(args: dict[str, Any]) -> dict[str, Any]:
        return await apply_tools.read_answers(
            _uow(request),
            candidate_id=CandidateId(str(principal.candidate_id)),
            application_id=_application_id(args),
        )

    async def answer_application(args: dict[str, Any]) -> dict[str, Any]:
        return await apply_tools.record_answers(
            _uow(request),
            request.app.state.run_registry,
            candidate_id=CandidateId(str(principal.candidate_id)),
            application_id=_application_id(args),
            answers={str(key): str(value) for key, value in (args.get("answers") or {}).items()},
        )

    async def get_application_preview(args: dict[str, Any]) -> dict[str, Any]:
        return await apply_tools.build_preview(
            _uow(request),
            request.app.state.run_registry,
            HmacTokenSigner(request.app.state.settings.security.master_key.encode()),
            SystemClock(),
            candidate_id=CandidateId(str(principal.candidate_id)),
            application_id=_application_id(args),
            resume_id=str(args["resume_id"]) if args.get("resume_id") else None,
        )

    async def get_application_confirmation(args: dict[str, Any]) -> dict[str, Any]:
        return await apply_tools.read_confirmation(
            _uow(request),
            candidate_id=CandidateId(str(principal.candidate_id)),
            application_id=_application_id(args),
        )

    async def check_confirmation_mail(args: dict[str, Any]) -> dict[str, Any]:
        settings = request.app.state.settings
        mail = build_mail_search(settings, candidate_id=str(principal.candidate_id))
        if mail is None:
            # Optional, never a stop: autopilot carries on with the next job.
            return {
                "application_id": str(_application_id(args)),
                "checked": False,
                "reason": "no mailbox server is connected; the application stays as it is "
                "and the run carries on",
            }
        try:
            return await confirmation_check.check_confirmation_mail(
                _uow(request),
                mail,
                candidate_id=CandidateId(str(principal.candidate_id)),
                application_id=_application_id(args),
                window=timedelta(hours=settings.mail_confirmation.window_hours),
            )
        except PermanentError as exc:
            raise ToolError(ErrorCode.NOT_FOUND, str(exc)) from exc

    return {
        "check_confirmation_mail": check_confirmation_mail,
        "list_application_answers": list_application_answers,
        "answer_application": answer_application,
        "get_application_preview": get_application_preview,
        "get_application_confirmation": get_application_confirmation,
    }


def _source_for_url(url: str) -> JobSource:
    """The source that can read this one link: Workable by host, else any page."""
    from urllib.parse import urlsplit

    from app.infrastructure.sources.ashby import AshbySource
    from app.infrastructure.sources.generic import GenericSource
    from app.infrastructure.sources.workable import WorkableSource

    parsed = urlsplit(url)
    if (parsed.hostname or "").lower() == "jobs.ashbyhq.com":
        parts = parsed.path.strip("/").split("/")
        if len(parts) >= 2 and parts[0]:
            return AshbySource(parts[0], company=parts[0])
    if (parsed.hostname or "").lower() == "apply.workable.com":
        return WorkableSource("")
    return GenericSource()


def _import_handlers(*, request: Request, principal: Any) -> dict[str, ToolHandler]:
    async def import_job_by_url(args: dict[str, Any]) -> dict[str, Any]:
        url = str(args["url"]).strip()
        if not url.lower().startswith("https://"):
            raise ToolError(ErrorCode.INVALID_ARGUMENTS, "Use an https job link.")
        source = _source_for_url(url)
        try:
            try:
                raw = await source.get_job(url)
            finally:
                await source.close()
            async with _uow(request) as uow:
                return await import_job(uow=uow, candidate_id=principal.candidate_id, raw=raw)
        except PermanentError as exc:
            raise ToolError(ErrorCode.INVALID_ARGUMENTS, str(exc)) from exc
        except TransientError as exc:
            raise ToolError(ErrorCode.UNAVAILABLE, str(exc)) from exc

    return {"import_job_by_url": import_job_by_url}


def _decision_handlers(*, request: Request, principal: Any) -> dict[str, Any]:
    async def get_dashboard_updates(_args: dict[str, Any]) -> dict[str, Any]:
        from app.application.answers.standing_facts import _user_facts, _view, slot_for_title
        from app.application.settings.use_cases import get_settings
        from app.infrastructure.host_bridge import updates

        owner = principal.candidate_id
        async with _uow(request) as uow:
            saved = await get_settings(uow=uow, candidate_id=owner)
            facts = await _user_facts(uow, owner)
        return {
            **(
                await updates(str(owner), limit=5, compact=True)
                if request.app.state.settings.host_bridge.enabled
                else {"events": []}
            ),
            "settings_version": saved.version,
            "preferences": saved.preferences.to_dict(),
            "standing_answers": [_view(fact, slot_for_title(fact.title)) for fact in facts[:30]],
            "search_note": "Dashboard search executes in the plugin; do not duplicate it.",
        }

    async def get_user_decisions(args: dict[str, Any]) -> dict[str, Any]:
        kind = args.get("kind")
        if kind is not None and kind not in DECISION_KINDS:
            raise ToolError(ErrorCode.INVALID_ARGUMENTS, "Unknown decision kind.")
        async with _uow(request) as uow:
            decisions = await SqlUserDecisionRepository(uow.session).list(
                str(principal.candidate_id), kind=kind, limit=int(args.get("limit", 100))
            )
        return {"decisions": [decision.to_dict() for decision in decisions]}

    return {
        "get_user_decisions": get_user_decisions,
        "get_dashboard_updates": get_dashboard_updates,
    }


def _tailoring_handlers(*, request: Request, principal: Any) -> dict[str, ToolHandler]:
    """Host-edited CV: the calling agent proposes operations, this server validates."""

    async def get_tailoring_task(args: dict[str, Any]) -> dict[str, Any]:
        try:
            async with _uow(request) as uow:
                return await prepare_host_tailoring(
                    uow=uow,
                    candidate_id=principal.candidate_id,
                    resume_id=ResumeId(str(args["resume_id"])),
                    job_id=JobId(str(args["job_id"])),
                )
        except PermanentError as exc:
            raise ToolError(ErrorCode.NOT_FOUND, str(exc)) from exc

    return {"get_tailoring_task": get_tailoring_task}


async def _settle_scan(*, uow: Any, candidate_id: Any, reviewed: int) -> None:
    """Mark the scan the dashboard is waiting on as answered by the host.

    A scan is the candidate asking to be shown something. When verdicts come
    back, the request that was waiting has been served: its row says how many
    postings the host actually judged, which is what the dashboard reports.
    Nothing is created when no scan was waiting, so a host that runs
    `/recommend` unprompted leaves no phantom request behind.
    """
    from sqlalchemy import select

    from app.infrastructure.db.models import FitScan

    row = (
        await uow.session.execute(
            select(FitScan)
            .where(
                FitScan.candidate_id == str(candidate_id),
                FitScan.status == "REQUESTED",
            )
            .order_by(FitScan.requested_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None:
        return
    row.status = "ANSWERED"
    row.jobs_reviewed = int(row.jobs_reviewed) + reviewed
    row.answered_at = datetime.now(UTC)


def _fit_handlers(*, request: Request, principal: Any) -> dict[str, ToolHandler]:
    """Host-judged job fit: the calling agent reads the postings, this server stores."""

    async def get_fit_task(args: dict[str, Any]) -> dict[str, Any]:
        try:
            async with _uow(request) as uow:
                settings = await get_settings(uow=uow, candidate_id=principal.candidate_id)
                limit = int(args.get("limit") or DEFAULT_BATCH)
                return await prepare_fit_review(
                    uow=uow,
                    candidate_id=principal.candidate_id,
                    preferences=settings.preferences,
                    limit=limit,
                )
        except PermanentError as exc:
            raise ToolError(ErrorCode.INVALID_ARGUMENTS, str(exc)) from exc

    async def submit_fit(args: dict[str, Any]) -> dict[str, Any]:
        try:
            async with _uow(request) as uow:
                result = await record_fit_review(
                    uow=uow,
                    candidate_id=principal.candidate_id,
                    verdicts=list(args["verdicts"]),
                )
                await _settle_scan(
                    uow=uow,
                    candidate_id=principal.candidate_id,
                    reviewed=int(result["recorded"]),
                )
                await uow.commit()
                return result
        except PermanentError as exc:
            raise ToolError(ErrorCode.INVALID_ARGUMENTS, str(exc)) from exc

    return {"get_fit_task": get_fit_task, "submit_fit": submit_fit}


def _cv_parse_handlers(*, request: Request, principal: Any) -> dict[str, ToolHandler]:
    async def get_cv_parse_task(args: dict[str, Any]) -> dict[str, Any]:
        from app.application.candidate.host_parse import prepare_cv_parse

        try:
            async with _uow(request) as uow:
                return await prepare_cv_parse(
                    uow,
                    principal.candidate_id,
                    ResumeId(str(args["resume_id"])) if args.get("resume_id") else None,
                    cursor=int(args.get("cursor", 0)),
                    force=bool(args.get("force", False)),
                )
        except PermanentError as exc:
            raise ToolError(ErrorCode.INVALID_ARGUMENTS, str(exc)) from exc

    async def submit_cv_parse(args: dict[str, Any]) -> dict[str, Any]:
        from app.application.candidate.host_parse import record_cv_parse

        try:
            async with _uow(request) as uow:
                return await record_cv_parse(
                    uow,
                    principal.candidate_id,
                    ResumeId(str(args["resume_id"])),
                    content_hash=str(args["content_hash"]),
                    fields=dict(args.get("fields", {})),
                    facts=list(args["facts"]),
                    user_id=getattr(principal, "user_id", None),
                )
        except PermanentError as exc:
            raise ToolError(ErrorCode.INVALID_ARGUMENTS, str(exc)) from exc

    return {"get_cv_parse_task": get_cv_parse_task, "submit_cv_parse": submit_cv_parse}


def _rating_handlers(*, request: Request, principal: Any) -> dict[str, ToolHandler]:
    """Host-evaluated CV rating: the calling agent judges, this server validates."""

    async def get_rating_task(args: dict[str, Any]) -> dict[str, Any]:
        try:
            async with _uow(request) as uow:
                return await prepare_host_rating(
                    uow=uow,
                    candidate_id=principal.candidate_id,
                    resume_id=ResumeId(str(args["resume_id"])),
                    job_id=JobId(str(args["job_id"])),
                )
        except PermanentError as exc:
            raise ToolError(ErrorCode.NOT_FOUND, str(exc)) from exc

    async def submit_rating(args: dict[str, Any]) -> dict[str, Any]:
        try:
            async with _uow(request) as uow:
                rating = await record_host_rating(
                    uow=uow,
                    candidate_id=principal.candidate_id,
                    resume_id=ResumeId(str(args["resume_id"])),
                    job_id=JobId(str(args["job_id"])),
                    assessments=list(args["assessments"]),
                )
        except PermanentError as exc:
            raise ToolError(ErrorCode.INVALID_ARGUMENTS, str(exc)) from exc
        return {"rating": asdict(rating), "evaluated_by": "host_agent"}

    async def screen(args: dict[str, Any]) -> dict[str, Any]:
        try:
            async with _uow(request) as uow:
                return await screen_jobs(
                    uow=uow,
                    candidate_id=principal.candidate_id,
                    resume_id=ResumeId(str(args["resume_id"])),
                    job_ids=[str(value) for value in args["job_ids"]],
                    extra_excluded_companies=[str(v) for v in args.get("exclude_companies") or []],
                    min_coverage=float(args.get("min_coverage", DEFAULT_MIN_COVERAGE)),
                )
        except PermanentError as exc:
            raise ToolError(ErrorCode.INVALID_ARGUMENTS, str(exc)) from exc

    def _bank(uow: Any) -> AnswerBank:
        return AnswerBank(
            repository=SqlAnswerBankRepository(uow.session),
            embeddings=UnavailableEmbeddings(),
            candidate_id=principal.candidate_id,
            clock=SystemClock(),
            ids=UuidGenerator(),
        )

    async def get_answer_task(args: dict[str, Any]) -> dict[str, Any]:
        try:
            async with _uow(request) as uow:
                return await prepare_answer_task(
                    bank=_bank(uow),
                    uow=uow,
                    candidate_id=principal.candidate_id,
                    resume_id=ResumeId(str(args["resume_id"])),
                    job_id=JobId(str(args["job_id"])),
                    questions=list(args["questions"]),
                )
        except PermanentError as exc:
            raise ToolError(ErrorCode.INVALID_ARGUMENTS, str(exc)) from exc

    def _signing_key() -> bytes:
        return str(request.app.state.settings.security.master_key).encode()

    async def answer_pending_questions(args: dict[str, Any]) -> dict[str, Any]:
        from app.application.answers.host_answers import answer_pending

        try:
            async with _uow(request) as uow:
                result = await answer_pending(
                    uow=uow,
                    candidate_id=principal.candidate_id,
                    resume_id=ResumeId(str(args["resume_id"])),
                    job_id=JobId(str(args["job_id"])),
                    items=list(args["answers"]),
                    signing_key=_signing_key(),
                    bank=_bank(uow),
                )
                await uow.commit()
                return result
        except PermanentError as exc:
            raise ToolError(ErrorCode.INVALID_ARGUMENTS, str(exc)) from exc

    async def submit_answers(args: dict[str, Any]) -> dict[str, Any]:
        try:
            async with _uow(request) as uow:
                bank = _bank(uow)
                result = await record_answers(
                    uow=uow,
                    candidate_id=principal.candidate_id,
                    resume_id=ResumeId(str(args["resume_id"])),
                    job_id=JobId(str(args["job_id"])),
                    questions=list(args["questions"]),
                    answers=list(args["answers"]),
                    bank=bank,
                    signing_key=_signing_key(),
                )
                await uow.commit()
                return result
        except PermanentError as exc:
            raise ToolError(ErrorCode.INVALID_ARGUMENTS, str(exc)) from exc

    async def record_cv_facts_tool(args: dict[str, Any]) -> dict[str, Any]:
        from app.application.answers.standing_facts import record_cv_facts

        try:
            async with _uow(request) as uow:
                result = await record_cv_facts(
                    uow,
                    principal.candidate_id,
                    list(args["facts"]),
                    resume_id=ResumeId(str(args["resume_id"])),
                )
                await uow.commit()
                return result
        except PermanentError as exc:
            raise ToolError(ErrorCode.INVALID_ARGUMENTS, str(exc)) from exc

    async def get_apply_route(args: dict[str, Any]) -> dict[str, Any]:
        return apply_route(str(args["apply_url"]))

    return {
        "get_apply_route": get_apply_route,
        "record_cv_facts": record_cv_facts_tool,
        "get_answer_task": get_answer_task,
        "submit_answers": submit_answers,
        "answer_pending_questions": answer_pending_questions,
        "get_rating_task": get_rating_task,
        "submit_rating": submit_rating,
        "screen_jobs": screen,
    }


def _job_handlers(
    *, request: Request, principal: Any, authority: dict[str, Any] | None = None
) -> dict[str, ToolHandler]:
    async def list_jobs(args: dict[str, Any]) -> dict[str, Any]:
        try:
            return await list_external_jobs(
                uow=_uow(request),
                candidate_id=principal.candidate_id,
                search=str(args.get("search") or "") or None,
                cursor=args.get("cursor"),
                limit=int(args.get("limit", 20)),
            )
        except PermanentError as exc:
            raise ToolError(
                ErrorCode.INVALID_ARGUMENTS, "The cursor or filters are invalid."
            ) from exc

    async def get_job(args: dict[str, Any]) -> dict[str, Any]:
        return await get_external_job(
            uow=_uow(request),
            candidate_id=principal.candidate_id,
            job_id=JobId(str(args["job_id"])),
        )

    async def get_search_preferences(_: dict[str, Any]) -> dict[str, Any]:
        async with _uow(request) as uow:
            result = await get_settings(uow=uow, candidate_id=principal.candidate_id)
        return {"preferences": result.preferences.to_dict()}

    async def get_profile(args: dict[str, Any]) -> dict[str, Any]:
        return await get_external_profile(
            uow=_uow(request),
            candidate_id=principal.candidate_id,
            limit=int(args.get("limit", 25)),
            cursor=args.get("cursor"),
        )

    async def list_applications(args: dict[str, Any]) -> dict[str, Any]:
        try:
            page = await read_owned_applications(
                candidate_id=principal.candidate_id,
                uow=_uow(request),
                cursor=args.get("cursor"),
                limit=int(args.get("limit", 20)),
            )
        except PermanentError as exc:
            raise ToolError(ErrorCode.INVALID_ARGUMENTS, "The cursor is invalid.") from exc
        return {
            "applications": [
                public_application(
                    record, ui_base_url=request.app.state.settings.mcp_server.ui_base_url
                )
                for record in page.items
            ],
            "next_cursor": page.next_cursor,
            "has_more": page.has_more,
        }

    async def inspect_application(args: dict[str, Any]) -> dict[str, Any]:
        async with _uow(request) as uow:
            assert uow.repositories is not None
            record = await get_owned_application(
                repository=uow.repositories.applications,
                candidate_id=principal.candidate_id,
                application_id=_application_id(args),
            )
        if record is None:
            raise ToolError(ErrorCode.NOT_FOUND, "No such application.")
        return public_application(
            record, ui_base_url=request.app.state.settings.mcp_server.ui_base_url
        )

    async def list_campaigns(args: dict[str, Any]) -> dict[str, Any]:
        return await list_external_campaigns(
            uow=_uow(request),
            owner=principal.candidate_id,
            limit=int(args.get("limit", 10)),
            cursor=args.get("cursor"),
        )

    async def inspect_campaign(args: dict[str, Any]) -> dict[str, Any]:
        return public_campaign(
            await inspect_owned_campaign(
                uow=_uow(request),
                candidate_id=principal.candidate_id,
                campaign_id=str(args["campaign_id"]),
            )
        )

    async def create_campaign(args: dict[str, Any]) -> dict[str, Any]:
        return await queue_command("create_campaign", args)

    async def rate_resume(args: dict[str, Any]) -> dict[str, Any]:
        return await queue_command("rate_resume", args)

    async def tailor_resume(args: dict[str, Any]) -> dict[str, Any]:
        return await queue_command("tailor_resume", args)

    async def submit_tailoring(args: dict[str, Any]) -> dict[str, Any]:
        return await queue_command("submit_tailoring", args)

    async def prepare_application(args: dict[str, Any]) -> dict[str, Any]:
        return await queue_command("prepare_application", args)

    async def get_application_review(args: dict[str, Any]) -> dict[str, Any]:
        data = await inspect_application(args)
        saved = await _operation_store(request).find_for_application(
            str(principal.candidate_id), str(_application_id(args))
        )
        async with _uow(request) as uow:
            assert uow.repositories is not None
            rows = await uow.repositories.answers.list_for_application(
                candidate_id=principal.candidate_id,
                application_id=_application_id(args),
            )
            resume_id = (saved.result or {}).get("resume_id") if saved is not None else None
            document = (
                await uow.repositories.resumes.get(
                    ResumeId(resume_id), candidate_id=principal.candidate_id
                )
                if resume_id
                else None
            )
        return {
            **data,
            "requires_human_review": True,
            "documents": [{"resume_id": str(document.id), "kind": document.kind.value}]
            if document
            else [],
            "answers": [
                {
                    "field_id": row.field_id,
                    "origin": restored_review_origin(row.origin),
                    "needs_user_input": row.needs_user_input,
                }
                for row in rows[:100]
            ],
            "form_inspected": False if saved is not None else None,
            "submission_authorized": False,
        }

    async def get_operation(args: dict[str, Any]) -> dict[str, Any]:
        return (
            await _operations(request).get(str(principal.candidate_id), str(args["operation_id"]))
        ).view()

    async def cancel_operation(args: dict[str, Any]) -> dict[str, Any]:
        return await _operations(request).cancel(
            str(principal.candidate_id), str(args["operation_id"])
        )

    async def open_application(args: dict[str, Any]) -> dict[str, Any]:
        return await queue_command("open_application", args)

    async def submit_application(args: dict[str, Any]) -> dict[str, Any]:
        return await queue_command("submit_application", args)

    async def queue_command(name: str, args: dict[str, Any]) -> dict[str, Any]:
        if not request.app.state.settings.mcp_server.accept_new_commands:
            raise ToolError(
                ErrorCode.UNAVAILABLE, "New commands are paused while accepted work drains."
            )
        if name in {"search_jobs", "create_campaign"} and not str(args.get("query", "")).strip():
            raise ToolError(ErrorCode.INVALID_ARGUMENTS, "A search query is required.")
        arguments = {key: value for key, value in args.items() if key != "idempotency_key"}
        arguments["_mcp_authority"] = authority or {"kind": "local"}
        record, replayed = await _operations(request).start(
            str(principal.candidate_id),
            name,
            str(args["idempotency_key"]),
            arguments,
        )
        return {**record.view(), "replayed": replayed, "accepted": True}

    async def search_jobs(args: dict[str, Any]) -> dict[str, Any]:
        return await queue_command("search_jobs", args)

    async def verify_job(args: dict[str, Any]) -> dict[str, Any]:
        return await queue_command("verify_job", args)

    return {
        "fill_application": lambda args: queue_command("fill_application", args),
        "pause_application": lambda args: queue_command("pause_application", args),
        "resume_application": lambda args: queue_command("resume_application", args),
        "open_application": open_application,
        "submit_application": submit_application,
        **_apply_sync_handlers(request=request, principal=principal),
        "list_jobs": list_jobs,
        "get_operation": get_operation,
        "prepare_application": prepare_application,
        "get_application_review": get_application_review,
        "rate_resume": rate_resume,
        **_fit_handlers(request=request, principal=principal),
        **_rating_handlers(request=request, principal=principal),
        **_cv_parse_handlers(request=request, principal=principal),
        **_tailoring_handlers(request=request, principal=principal),
        **_decision_handlers(request=request, principal=principal),
        **_import_handlers(request=request, principal=principal),
        "tailor_resume": tailor_resume,
        "submit_tailoring": submit_tailoring,
        "create_campaign": create_campaign,
        "list_campaigns": list_campaigns,
        "inspect_campaign": inspect_campaign,
        "cancel_operation": cancel_operation,
        "search_jobs": search_jobs,
        "verify_job": verify_job,
        "get_job": get_job,
        "get_search_preferences": get_search_preferences,
        "get_profile": get_profile,
        "list_applications": list_applications,
        "inspect_application": inspect_application,
    }


@router.get("/tools", summary="Tools visible to this connection")
async def list_tools(request: Request, principal: Any = Depends_principal) -> dict[str, Any]:
    _require_enabled(request)
    await _refresh_scope_overrides(request)
    dispatcher = _build_dispatcher(request, principal)
    return {"tools": [tool.descriptor() for tool in await dispatcher.visible_tools()]}


@router.post("/tools/{name}", summary="Run one registered tool")
async def call_tool(
    name: str, body: ToolCall, request: Request, principal: Any = Depends_principal
) -> dict[str, Any]:
    _require_enabled(request)
    await _refresh_scope_overrides(request)
    return await _build_dispatcher(request, principal).call(name, body.arguments)
