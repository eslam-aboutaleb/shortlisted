"""Candidate-scoped connection preferences and real, bounded diagnostics."""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app.application.connections.diagnostics import BrowserProbeResult, FunctionalBrowserProbe
from app.application.connections.effective import (
    EffectiveCapabilityResolver,
    guard_sources,
    resolve_connection,
    restrict_provider,
)
from app.application.connections.providers import ProviderReadiness
from app.domain.connections.capability import (
    ConnectionCapability,
    ConnectionStatus,
    ProviderPreference,
    ServiceType,
)
from app.domain.ports import DocumentParser, JobQuery, Storage
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.provider_registry import provider_factory
from app.interfaces.api.routers.deps import Depends_principal
from app.interfaces.api.routers.resumes import get_parser, get_storage
from app.interfaces.api.schemas.connections import (
    CompatibilityMatrixEntrySchema,
    ConnectionCapabilityResponse,
    ConnectionConfigureRequest,
    ConnectionTestResponse,
    ParserFunctionalTestRequest,
    ProviderCapabilityResponse,
    ProviderConfigureRequest,
)

router = APIRouter(prefix="/connections", tags=["connections"])


def get_uow() -> SqlAlchemyUnitOfWork:
    return SqlAlchemyUnitOfWork()


Depends_uow = Depends(get_uow)
Depends_storage = Depends(get_storage)
Depends_parser = Depends(get_parser)


def _default(service: ServiceType) -> ConnectionCapability:
    return ConnectionCapability(
        service_type=service,
        name=service.value.replace("_", " ").title(),
        status=ConnectionStatus.NOT_CONFIGURED,
        enabled=False,
    )


def _to_response(cap: ConnectionCapability) -> ConnectionCapabilityResponse:
    return ConnectionCapabilityResponse(
        service_type=cap.service_type,
        name=cap.name,
        status=cap.status,
        enabled=cap.enabled,
        scopes=cap.scopes,
        metadata=cap.metadata,
        last_tested_at=cap.last_tested_at,
        error_message=cap.error_message,
    )


async def _effective_response(
    cap: ConnectionCapability,
    request: Request,
    preferences: list[ProviderPreference] | None = None,
) -> ConnectionCapabilityResponse:
    """Runtime facts, with no network calls or provider credentials in the response."""
    factory = provider_factory(request)
    descriptors = await factory.list(cap.service_type)
    supported = factory.supports(cap.service_type)
    configured = any(descriptor.configured for descriptor in descriptors)
    providers = sorted({descriptor.provider_id.split(":", 1)[0] for descriptor in descriptors})
    reason = (
        "NO_ADAPTER"
        if not supported
        else "USER_DISABLED"
        if not cap.enabled
        else "PROVIDER_UNHEALTHY"
        if not configured and any(d.reason == "PROVIDER_UNHEALTHY" for d in descriptors)
        else "CONFIGURATION_REQUIRED"
        if not configured
        else "PROVIDER_UNHEALTHY"
        if cap.error_message
        else None
    )
    by_provider = {p.provider_id: p for p in preferences or []}
    provider_decisions = [
        restrict_provider(
            resolve_connection(cap, configured=d.configured),
            by_provider.get(d.provider_id),
            "search" if cap.service_type == ServiceType.SEARCH else None,
        )
        for d in descriptors
    ]
    authorized = any(d.authorized for d in provider_decisions)
    if cap.enabled and configured and not authorized:
        reason = next((d.reason for d in provider_decisions if d.reason), reason)
    unhealthy = any(d.reason == "PROVIDER_UNHEALTHY" for d in descriptors) and not configured
    healthy = (
        False if unhealthy else None if cap.last_tested_at is None else not bool(cap.error_message)
    )
    # A basic liveness test can never verify form filling, submission or parsing
    # a candidate's CV. Only the bounded real search query attests to search.
    operational = bool(
        authorized
        and healthy
        and cap.service_type == ServiceType.SEARCH
        and cap.metadata.get("probe_type") == "functional"
    )
    status = (
        ConnectionStatus.DISCONNECTED
        if not cap.enabled
        else ConnectionStatus.DEGRADED
        if unhealthy or cap.error_message
        else ConnectionStatus.NOT_CONFIGURED
        if not configured
        else ConnectionStatus.CONNECTED
        if operational
        else ConnectionStatus.AVAILABLE
    )
    response = _to_response(replace(cap, status=status))
    return response.model_copy(
        update={
            "supported": supported,
            "configured": configured,
            "healthy": healthy,
            "authorized": authorized,
            "operational": operational,
            "reason": reason,
            "providers": providers,
            "configuration_mode": "restart_required",
            "test_only": any(descriptor.test_only for descriptor in descriptors),
            # Never return arbitrary legacy provider metadata or uncorroborated scopes.
            "metadata": {
                k: v
                for k, v in cap.metadata.items()
                if k
                in {
                    "probe_type",
                    "probe_scope",
                    "observed_at",
                    "provenance",
                    "provider",
                    "test_only",
                }
            },
            "scopes": ["search"] if operational else [],
        }
    )


@router.get("", response_model=list[ConnectionCapabilityResponse])
@router.get("/", response_model=list[ConnectionCapabilityResponse])
async def list_connections(
    request: Request, principal: Any = Depends_principal, uow: SqlAlchemyUnitOfWork = Depends_uow
) -> list[ConnectionCapabilityResponse]:
    async with uow:
        assert uow.repositories is not None
        stored = await uow.repositories.tool_connections.list_all(
            candidate_id=str(principal.candidate_id)
        )
        by_type = {c.service_type: c for c in stored}
        result = []
        for service in ServiceType:
            cap = by_type.get(service)
            if cap is None:
                cap = _default(service)
                facts = await _effective_response(replace(cap, enabled=True), request)
                cap = replace(cap, enabled=facts.configured)
            preferences = await uow.repositories.tool_connections.list_providers(
                service, candidate_id=str(principal.candidate_id)
            )
            result.append(await _effective_response(cap, request, preferences))
        return result


def _provider_response(
    readiness: ProviderReadiness,
    cap: ConnectionCapability | None,
    preference: ProviderPreference | None,
) -> ProviderCapabilityResponse:
    decision = restrict_provider(
        resolve_connection(cap, configured=readiness.configured), preference, None
    )
    allowed = (
        readiness.scopes
        if preference is None or preference.allowed_scopes is None
        else readiness.scopes & preference.allowed_scopes
    )
    return ProviderCapabilityResponse(
        service_type=readiness.service,
        provider_id=readiness.provider_id,
        supported=readiness.supported,
        configured=readiness.configured,
        enabled=decision.enabled,
        authorized=decision.authorized and bool(allowed),
        reason=(
            decision.reason or readiness.reason or ("SCOPE_RESTRICTED" if not allowed else None)
        ),
        declared_scopes=sorted(readiness.scopes),
        allowed_scopes=sorted(allowed) if decision.authorized else [],
        revision=preference.revision if preference else 0,
        test_only=readiness.test_only,
        configuration_mode=readiness.configuration_mode,
    )


class SourceCatalogEntry(BaseModel):
    """One advertised provider's honest state. No board tokens, no secrets."""

    provider_id: str
    label: str
    kind: str
    transport: str
    status: str
    implemented: bool
    configured: bool
    compliance_allowed: bool
    board_count: int
    supports_search: bool
    requires_credentials: bool
    config_fields: list[str]
    detail: str | None


class SourceBlocker(BaseModel):
    code: str
    message: str


class SourceCatalogResponse(BaseModel):
    search_ready: bool
    blocker: SourceBlocker | None
    providers: list[SourceCatalogEntry]


@router.get("/search/catalog", response_model=SourceCatalogResponse)
async def source_catalog(
    request: Request, principal: Any = Depends_principal
) -> SourceCatalogResponse:
    """Every provider the deployment advertises, labelled from real adapters.

    `search_ready` is true only when an implemented, compliance-allowed
    provider is configured; credentials for an adapter this build does not
    ship never count. Names of environment variables are returned, values
    and board lists are not.
    """
    del principal
    from app.infrastructure.sources.catalog import CatalogStatus, build_source_catalog

    descriptors = build_source_catalog(request.app.state.settings)
    ready = any(d.status is CatalogStatus.CONFIGURED for d in descriptors)
    return SourceCatalogResponse(
        search_ready=ready,
        blocker=None
        if ready
        else SourceBlocker(
            code="NO_JOB_SOURCE_CONFIGURED",
            message=(
                "No job source is configured. Ask the server administrator to enable "
                "an approved source; nothing will be searched until then."
            ),
        ),
        providers=[
            SourceCatalogEntry(
                provider_id=d.provider_id,
                label=d.label,
                kind=d.kind,
                transport=d.transport,
                status=d.status.value,
                implemented=d.implemented,
                configured=d.configured,
                compliance_allowed=d.compliance_allowed,
                board_count=d.board_count,
                supports_search=d.supports_search,
                requires_credentials=d.requires_credentials,
                config_fields=list(d.config_fields),
                detail=d.detail,
            )
            for d in descriptors
        ],
    )


@router.get("/{service_type}/providers", response_model=list[ProviderCapabilityResponse])
async def list_providers(
    service_type: ServiceType,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> list[ProviderCapabilityResponse]:
    descriptors = await provider_factory(request).list(service_type)
    owner = str(principal.candidate_id)
    async with uow:
        assert uow.repositories is not None
        cap = await uow.repositories.tool_connections.get(service_type, candidate_id=owner)
        preferences = {
            p.provider_id: p
            for p in await uow.repositories.tool_connections.list_providers(
                service_type, candidate_id=owner
            )
        }
    return [_provider_response(d, cap, preferences.get(d.provider_id)) for d in descriptors]


@router.post(
    "/{service_type}/providers/{provider_id}/configure", response_model=ProviderCapabilityResponse
)
async def configure_provider(
    service_type: ServiceType,
    provider_id: str,
    *,
    body: ProviderConfigureRequest,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> ProviderCapabilityResponse:
    if service_type != ServiceType.SEARCH:
        raise HTTPException(
            status_code=422,
            detail="Provider restrictions are currently supported for search adapters",
        )
    descriptor = await provider_factory(request).describe(service_type, provider_id)
    if not descriptor.supported:
        raise HTTPException(status_code=404, detail="Provider is not registered")
    scopes = None if body.allowed_scopes is None else frozenset(body.allowed_scopes)
    if scopes is not None and not scopes <= descriptor.scopes:
        raise HTTPException(
            status_code=422, detail="Scopes can only restrict the provider's declared permissions"
        )
    owner = str(principal.candidate_id)
    preference = ProviderPreference(
        service_type, provider_id, body.enabled, scopes, body.expected_revision + 1
    )
    async with uow:
        assert uow.repositories is not None
        if "allowed_scopes" not in body.model_fields_set:
            existing = await uow.repositories.tool_connections.get_provider(
                service_type, provider_id, candidate_id=owner
            )
            preference = replace(
                preference, allowed_scopes=existing.allowed_scopes if existing else None
            )
        if not await uow.repositories.tool_connections.configure_provider(
            preference,
            candidate_id=owner,
            expected_revision=body.expected_revision,
        ):
            raise HTTPException(
                status_code=409, detail="Provider settings changed; refresh before saving"
            )
        cap = await uow.repositories.tool_connections.get(service_type, candidate_id=owner)
        await uow.commit()
    return _provider_response(descriptor, cap, preference)


@router.post("/{service_type}/configure", response_model=ConnectionCapabilityResponse)
async def configure_connection(
    service_type: ServiceType,
    body: ConnectionConfigureRequest,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> ConnectionCapabilityResponse:
    # Until a provider-specific secure credential adapter exists, reject rather
    # than silently discard a secret or save it in generic public metadata.
    if body.credentials or body.metadata:
        raise HTTPException(
            status_code=422,
            detail=(
                "Configure provider credentials through server settings; generic "
                "credential/metadata storage is not supported"
            ),
        )
    if body.scopes:
        raise HTTPException(
            status_code=422,
            detail="Scopes are supplied by the provider, not granted by this endpoint",
        )
    owner = str(principal.candidate_id)
    async with uow:
        assert uow.repositories is not None
        cap = await uow.repositories.tool_connections.get(service_type, candidate_id=owner)
        cap = replace(cap or _default(service_type))
        if body.enabled is not None:
            cap.enabled = body.enabled
        cap.status = (
            ConnectionStatus.NOT_CONFIGURED if cap.enabled else ConnectionStatus.DISCONNECTED
        )
        cap.last_tested_at = None
        cap.metadata = {}
        cap.error_message = None
        result = await uow.repositories.tool_connections.upsert(cap, candidate_id=owner)
        await uow.commit()
        preferences = await uow.repositories.tool_connections.list_providers(
            service_type, candidate_id=owner
        )
        return await _effective_response(result, request, preferences)


class ProbeUnavailableError(Exception):
    """A safe diagnostic message owned by this adapter."""


async def _probe(service: ServiceType, request: Request) -> str:
    if service == ServiceType.MODELS:
        llm = getattr(request.app.state, "llm", None)
        if llm is None or not await llm.is_reachable():
            raise ProbeUnavailableError("No reachable LLM provider")
        return "Configured LLM provider responded to its liveness probe."
    if service == ServiceType.SEARCH:
        from app.interfaces.api.routers.discovery import get_sources

        factory = request.app.dependency_overrides.get(get_uow, get_uow)
        owner = str(request.state.probe_candidate_id)
        for source in guard_sources(
            get_sources(request), EffectiveCapabilityResolver(factory, owner)
        ):
            if await source.is_configured():
                await source.search(JobQuery(keywords=("software engineer",), limit=1))
                return f"Search provider {source.name} responded to a test query."
        raise ProbeUnavailableError("No configured search source")
    if service == ServiceType.BROWSER:
        from playwright.async_api import async_playwright

        async with async_playwright() as driver:
            browser = await driver.chromium.launch(headless=True)
            try:
                page = await browser.new_page()
                await page.set_content("<title>Connection probe</title>")
                if await page.title() != "Connection probe":
                    raise ProbeUnavailableError("Browser observation failed")
            finally:
                await browser.close()
        return "An isolated browser launched, rendered a local page, and closed."
    if service == ServiceType.CV_PARSER:
        from io import BytesIO

        from pypdf import PdfReader, PdfWriter

        output = BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.write(output)
        output.seek(0)
        if len(PdfReader(output).pages) != 1:
            raise ProbeUnavailableError("PDF parser probe failed")
        return "PDF parser read a generated one-page fixture."
    raise ProbeUnavailableError("No executable provider adapter is installed for this service")


@router.post("/{service_type}/test", response_model=ConnectionTestResponse)
async def test_connection(
    service_type: ServiceType,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> ConnectionTestResponse:
    owner = str(principal.candidate_id)
    async with uow:
        assert uow.repositories is not None
        stored = await uow.repositories.tool_connections.get(service_type, candidate_id=owner)
    cap = replace(stored or _default(service_type))
    if stored is None:
        facts = await _effective_response(replace(cap, enabled=True), request)
        cap.enabled = facts.configured
    start = time.perf_counter()
    try:
        if not cap.enabled:
            raise ProbeUnavailableError("Connection is disabled; enable it before testing")
        request.state.probe_candidate_id = owner
        message = await asyncio.wait_for(_probe(service_type, request), timeout=15)
        success = True
        cap.status = ConnectionStatus.AVAILABLE
        cap.metadata = {
            "probe_type": "functional" if service_type == ServiceType.SEARCH else "basic",
            "probe_scope": "search" if service_type == ServiceType.SEARCH else "local_liveness",
            "observed_at": datetime.now(UTC).isoformat(),
        }
    except Exception as exc:
        success = False
        # Never persist exception strings that could contain provider credentials.
        message = (
            str(exc)
            if isinstance(exc, ProbeUnavailableError)
            else f"Provider probe failed ({type(exc).__name__})"
        )
        cap.status = ConnectionStatus.DEGRADED
    cap.last_tested_at = datetime.now(UTC)
    cap.error_message = None if success else message
    async with uow:
        assert uow.repositories is not None
        # A disconnect while a probe was in flight wins over the stale result.
        latest = await uow.repositories.tool_connections.get(service_type, candidate_id=owner)
        if latest is not None and not latest.enabled:
            cap = latest
            success = False
            message = "Connection was disconnected during the probe"
        else:
            await uow.repositories.tool_connections.upsert(cap, candidate_id=owner)
            await uow.commit()
    return ConnectionTestResponse(
        service_type=service_type,
        status=cap.status,
        success=success,
        latency_ms=round((time.perf_counter() - start) * 1000, 2),
        message=message,
    )


@router.post("/{service_type}/disconnect", response_model=ConnectionCapabilityResponse)
async def disconnect_connection(
    service_type: ServiceType,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> ConnectionCapabilityResponse:
    owner = str(principal.candidate_id)
    async with uow:
        assert uow.repositories is not None
        cap = await uow.repositories.tool_connections.get(service_type, candidate_id=owner)
        cap = replace(
            cap or _default(service_type),
            status=ConnectionStatus.DISCONNECTED,
            enabled=False,
            metadata={},
            error_message=None,
        )
        result = await uow.repositories.tool_connections.upsert(cap, candidate_id=owner)
        await uow.commit()
        preferences = await uow.repositories.tool_connections.list_providers(
            service_type, candidate_id=owner
        )
        return await _effective_response(result, request, preferences)


@router.get("/compatibility", response_model=list[CompatibilityMatrixEntrySchema])
async def get_compatibility_matrix(
    principal: Any = Depends_principal,
) -> list[CompatibilityMatrixEntrySchema]:
    # Adapter presence is not proof of live-site compatibility.
    from app.domain.connections.capability import DEFAULT_COMPATIBILITY_MATRIX

    _ = principal
    return [
        CompatibilityMatrixEntrySchema(
            ats_name=entry.ats_name,
            direct_fill=False,
            questionnaire_fill=False,
            file_upload=False,
            status_tracking=False,
            notes=(
                "Adapter listed, but live-site compatibility has not been "
                "verified by this deployment."
            ),
        )
        for entry in DEFAULT_COMPATIBILITY_MATRIX
    ]


@router.post("/cv_parser/functional-test", response_model=ConnectionTestResponse)
async def functional_parser_test(
    body: ParserFunctionalTestRequest,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    storage: Storage = Depends_storage,
    parser: DocumentParser = Depends_parser,
) -> ConnectionTestResponse:
    from app.application.connections.diagnostics import check_selected_cv
    from app.application.resume.conflict import ResumeNotFoundError
    from app.domain.common.errors import BlockedError
    from app.domain.common.ids import ResumeId

    owner = str(principal.candidate_id)
    start = time.perf_counter()
    async with uow:
        try:
            success = await asyncio.wait_for(
                check_selected_cv(
                    owner=principal.candidate_id,
                    resume_id=ResumeId(str(body.resume_id)),
                    expected_fields=body.expected_fields,
                    uow=uow,
                    storage=storage,
                    parser=parser,
                ),
                timeout=15,
            )
        except ResumeNotFoundError as exc:
            raise HTTPException(status_code=404, detail="CV not found") from exc
        except BlockedError:
            raise
        except Exception:
            success = False
    return await _record_functional_probe(
        uow=uow,
        owner=owner,
        service=ServiceType.CV_PARSER,
        success=success,
        message=(
            "Selected CV was parsed and all supplied fields were corroborated."
            if success
            else "Selected CV could not corroborate all supplied fields. Check the file and retry."
        ),
        provider=type(parser).__name__,
        scope="selected_cv_parse",
        provenance="candidate_selected_document",
        started=start,
    )


async def _record_functional_probe(
    *,
    uow: SqlAlchemyUnitOfWork,
    owner: str,
    service: ServiceType,
    success: bool,
    message: str,
    provider: str,
    scope: str,
    provenance: str,
    started: float,
    test_only: bool = False,
    counts: BrowserProbeResult | None = None,
) -> ConnectionTestResponse:
    from app.application.connections.effective import require_service

    observed_at = datetime.now(UTC)
    status = ConnectionStatus.AVAILABLE if success else ConnectionStatus.DEGRADED
    metadata = {
        "probe_type": "functional",
        "probe_scope": scope,
        "observed_at": observed_at.isoformat(),
        "provider": provider,
        "provenance": provenance,
        "test_only": test_only,
    }
    async with uow:
        assert uow.repositories is not None
        await require_service(uow, owner, service)
        stored = await uow.repositories.tool_connections.get(service, candidate_id=owner)
        cap = replace(
            stored or _default(service),
            enabled=True,
            status=status,
            last_tested_at=observed_at,
            error_message=None if success else message,
            metadata=metadata,
        )
        await uow.repositories.tool_connections.upsert(cap, candidate_id=owner)
        await uow.commit()
    return ConnectionTestResponse(
        service_type=service,
        status=status,
        success=success,
        latency_ms=round((time.perf_counter() - started) * 1000, 2),
        message=message,
        probe_type="functional",
        provenance=provenance,
        scope=scope,
        provider=provider,
        observed_at=observed_at,
        test_only=test_only,
        inspected_fields=counts.inspected_fields if counts else None,
        filled_fields=counts.filled_fields if counts else None,
        submission_attempts=counts.submission_attempts if counts else None,
        external_requests=counts.external_requests if counts else None,
    )


def get_functional_browser_probe(request: Request) -> FunctionalBrowserProbe:
    from app.infrastructure.browser.functional_probe import NativeBrowserFunctionalProbe

    return NativeBrowserFunctionalProbe(request.app.state.settings.browser)


Depends_browser_probe = Depends(get_functional_browser_probe)


@router.post("/browser/functional-test", response_model=ConnectionTestResponse)
async def functional_browser_test(
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    probe: FunctionalBrowserProbe = Depends_browser_probe,
) -> ConnectionTestResponse:
    from app.domain.common.errors import BlockedError
    from app.interfaces.api.capabilities import connection_authorizer

    authorize = connection_authorizer(request, principal.candidate_id, ServiceType.BROWSER, get_uow)
    await authorize()
    start = time.perf_counter()
    counts = None
    try:
        counts = await asyncio.wait_for(probe.run(authorize=authorize), timeout=15)
    except BlockedError:
        raise
    except Exception:
        # No exception text, page data or guessed zero counts enter the record.
        counts = None
    await authorize()
    success = bool(
        counts is not None
        and counts.success
        and counts.inspected_fields >= counts.filled_fields > 0
        and counts.submission_attempts == 0
        and counts.external_requests == 0
    )
    return await _record_functional_probe(
        uow=uow,
        owner=str(principal.candidate_id),
        service=ServiceType.BROWSER,
        success=success,
        message=(
            "Local fixture form was inspected and filled without submission or external requests."
            if success
            else (
                "Local fixture form inspection/fill test failed. "
                "Live employer operations remain unverified."
            )
        ),
        provider="playwright_generic_fixture",
        scope="fixture_form_fill",
        provenance="local_ats_fixture",
        started=start,
        test_only=True,
        counts=counts,
    )
