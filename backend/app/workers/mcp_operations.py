"""Celery polls committed MCP commands; no broker acknowledgement can lose accepted work."""

import asyncio
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.application.capabilities.campaigns import CampaignCommands
from app.application.capabilities.delivery import (
    OperationContext,
    OperationHandler,
    OperationOutcome,
    OperationRunner,
)
from app.application.capabilities.discovery import DiscoveryCommands
from app.application.capabilities.external import TOOLS_BY_NAME, ErrorCode, ToolError
from app.application.capabilities.operations import OperationRecord
from app.application.capabilities.preparation import PreparationCommands
from app.application.capabilities.resumes import ResumeCommands
from app.config.settings import Settings, get_settings
from app.domain.common.ids import CandidateId
from app.domain.job.job import Job
from app.domain.ports import UnitOfWork
from app.infrastructure.composition import (
    build_configured_sources,
    build_fx_provider,
    build_source_registry,
    close_sources,
)
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.repositories.sql.capability_operations import SqlOperationStore
from app.infrastructure.db.repositories.sql.mcp_grants import SqlGrantStore
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.events.bus import InProcessEventBus
from app.infrastructure.observability.mcp import observe_operation
from app.infrastructure.queue.celery_app import celery_app
from app.workers.names import MCP_OPERATIONS_TASK
from app.workers.runtime import UnavailableFXRateProvider


def _scope_configured(scope: str | None, settings: Settings) -> bool:
    """A configured scope, or the scopes autopilot brings while it is enabled."""
    from app.infrastructure.db.runtime_options import LOCKED_OFF_SCOPES

    if scope in LOCKED_OFF_SCOPES:
        return settings.autopilot.enabled
    if scope == "browser:write" and settings.autopilot.enabled:
        return True
    return scope in settings.mcp_server.scopes


async def require_authority(
    record: OperationRecord, settings: Settings, grants: SqlGrantStore | None = None
) -> None:
    config = settings.mcp_server
    tool = TOOLS_BY_NAME.get(record.tool)
    if (
        not config.enabled
        or tool is None
        or not _scope_configured(tool.required_scope, settings)
        or (
            record.tool in {"search_jobs", "verify_job", "create_campaign"}
            and not config.discovery_enabled
        )
    ):
        raise ToolError(
            ErrorCode.POLICY_BLOCKED, "This operation is disabled or its authority was revoked."
        )
    if (
        record.tool in {"rate_resume", "tailor_resume", "submit_tailoring", "prepare_application"}
        and not config.preparation_enabled
    ):
        raise ToolError(ErrorCode.POLICY_BLOCKED, "Preparation operations are disabled.")
    if (
        tool.required_scope == "browser:write"
        or record.tool in {"open_application", "submit_application"}
    ) and not config.browser_enabled:
        raise ToolError(ErrorCode.POLICY_BLOCKED, "Browser assistance is disabled.")
    authority = record.arguments.get("_mcp_authority", {})
    kind = authority.get("kind", "local")
    if kind == "local":
        return
    if kind != "oauth" or grants is None or not config.hosted_enabled:
        raise ToolError(ErrorCode.FORBIDDEN, "The operation grant is not valid.")
    grant = await grants.get(record.principal, str(authority.get("grant_id", "")))
    try:
        expiry = datetime.fromisoformat(authority.get("token_expires_at", ""))
        valid = (
            grant is not None
            and not grant.revoked
            and min(grant.expires_at, expiry) > datetime.now(UTC)
            and grant.issuer == config.oidc_issuer
            and authority.get("resource") == config.oauth_resource
            and tool.required_scope in grant.scopes
            and tool.required_scope in authority.get("token_scopes", [])
        )
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise ToolError(ErrorCode.FORBIDDEN, "The operation grant expired or was revoked.")


def resume_handlers(settings: Settings, uow_factory: Any) -> dict[str, OperationHandler]:
    async def run(context: OperationContext) -> dict[str, Any]:
        from app.infrastructure.llm.gateway import build_llm_gateway
        from app.infrastructure.resume.rendering import PlaywrightResumeRenderer
        from app.infrastructure.resume.services import AtsValidationAdapter, build_resume_storage

        if not settings.llm.api_key and settings.llm.gateway_mode not in {"proxy", "codex"}:
            raise ToolError(
                ErrorCode.UNAVAILABLE, "Configure a model provider for resume assistance."
            )
        llm = build_llm_gateway(settings)
        try:
            commands = ResumeCommands(
                uow_factory=uow_factory,
                llm=llm,
                storage=build_resume_storage(settings),
                renderer=PlaywrightResumeRenderer(),
                validator=AtsValidationAdapter(),
            )
            if context.record.tool == "rate_resume":
                return await commands.rate(context)
            return await commands.tailor(context)
        finally:
            await llm.aclose()

    async def host_tailoring(context: OperationContext) -> dict[str, Any]:
        from app.infrastructure.resume.rendering import PlaywrightResumeRenderer
        from app.infrastructure.resume.services import AtsValidationAdapter, build_resume_storage

        commands = ResumeCommands(
            uow_factory=uow_factory,
            llm=None,
            storage=build_resume_storage(settings),
            renderer=PlaywrightResumeRenderer(),
            validator=AtsValidationAdapter(),
        )
        return await commands.submit_tailoring(context)

    return {"rate_resume": run, "tailor_resume": run, "submit_tailoring": host_tailoring}


def preparation_handlers(
    settings: Settings, uow_factory: Any, sources: Any
) -> dict[str, OperationHandler]:
    async def prepare(context: OperationContext) -> OperationOutcome:
        from app.application.capabilities.model import OperationModel, UnavailableModel
        from app.infrastructure.application.preparation import build_prepare_only_engine
        from app.infrastructure.llm.gateway import build_llm_gateway

        llm = (
            build_llm_gateway(settings)
            if settings.llm.api_key or settings.llm.gateway_mode in {"proxy", "codex"}
            else None
        )

        async def engine(
            work: UnitOfWork, job: Job, owner: CandidateId, current: OperationContext
        ) -> Any:
            model = (
                OperationModel(llm, current, uow_factory) if llm is not None else UnavailableModel()
            )
            return await build_prepare_only_engine(
                uow=cast(SqlAlchemyUnitOfWork, work),
                job=job,
                candidate_id=owner,
                llm=model,
                events=InProcessEventBus(),
                signing_key=settings.security.master_key,
            )

        try:
            return await PreparationCommands(
                uow_factory=uow_factory,
                engine_factory=engine,
                sources=sources,
                ui_base_url=settings.mcp_server.ui_base_url,
            ).prepare(context)
        finally:
            if llm is not None:
                await llm.aclose()

    return {"prepare_application": prepare}


async def _with_dashboard_options(config: Settings, engine: Any) -> Settings:
    """Apply the job-feed switches saved in the dashboard to this run's settings."""
    from app.infrastructure.db.runtime_options import apply_overrides, load_overrides

    try:
        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            repositories = uow.repositories
            assert repositories is not None
            return apply_overrides(config, await load_overrides(repositories.settings))
    except Exception:
        return config


def _model_gateway(config: Any) -> Any:
    """The model gateway, imported here so a keyless deployment still starts."""
    from app.infrastructure.llm.gateway import build_llm_gateway

    return build_llm_gateway(config)


async def execute(
    settings: Settings | None = None, *, principal: str | None = None
) -> dict[str, int]:
    config = settings or get_settings()
    if not config.mcp_server.worker_enabled:
        return {"processed": 0}
    engine = build_engine(config)
    config = await _with_dashboard_options(config, engine)
    registry = build_source_registry(config, job_sources=build_configured_sources(config))
    try:
        store = SqlOperationStore(async_sessionmaker(engine, expire_on_commit=False))

        def uow_factory() -> SqlAlchemyUnitOfWork:
            return SqlAlchemyUnitOfWork(engine=engine)

        commands = DiscoveryCommands(
            uow_factory,
            tuple(registry.job_sources()),
            build_fx_provider(config) or UnavailableFXRateProvider(),
            InProcessEventBus(),
            llm=_model_gateway(config),
        )

        async def authorize(record: OperationRecord) -> None:
            await require_authority(
                record, config, SqlGrantStore(async_sessionmaker(engine, expire_on_commit=False))
            )

        handlers = {
            **commands.handlers(),
            **resume_handlers(config, uow_factory),
            **preparation_handlers(config, uow_factory, tuple(registry.job_sources())),
            **CampaignCommands(
                uow_factory, tuple(source.name for source in registry.job_sources())
            ).handlers(),
        }
        runner = OperationRunner(
            store, handlers, authorize=authorize, principal=principal, observe=observe_operation
        )
        processed = 0
        while processed < 5 and await runner.run_once():
            processed += 1
        return {"processed": processed}
    finally:
        await close_sources(registry)
        await engine.dispose()


def _poll_operations() -> dict[str, int]:
    return asyncio.run(execute())


poll_operations: Any = celery_app.task(name=MCP_OPERATIONS_TASK, ignore_result=True)(
    _poll_operations
)
