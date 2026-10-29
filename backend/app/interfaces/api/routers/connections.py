"""Candidate-scoped connection preferences and real, bounded diagnostics."""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from datetime import UTC, datetime
from importlib.util import find_spec
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from app.application.connections.diagnostics import BrowserProbeResult, FunctionalBrowserProbe
from app.application.connections.effective import EffectiveCapabilityResolver, guard_sources
from app.domain.connections.capability import ConnectionCapability, ConnectionStatus, ServiceType
from app.domain.ports import DocumentParser, JobQuery, Storage
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.routers.deps import Depends_principal
from app.interfaces.api.routers.resumes import get_parser, get_storage
from app.interfaces.api.schemas.connections import (
    CompatibilityMatrixEntrySchema,
    ConnectionCapabilityResponse,
    ConnectionConfigureRequest,
    ConnectionTestResponse,
    ParserFunctionalTestRequest,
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
    cap: ConnectionCapability, request: Request
) -> ConnectionCapabilityResponse:
    """Runtime facts, with no network calls or provider credentials in the response."""
    from app.interfaces.api.routers.discovery import get_sources

    providers: list[str] = []
    supported = False
    configured = False
    if cap.service_type == ServiceType.SEARCH:
        providers = sorted({source.name for source in get_sources(request)})
        supported = True
        checks = await asyncio.gather(
            *(source.is_configured() for source in get_sources(request)), return_exceptions=True
        )
        configured = any(result is True for result in checks)
    elif cap.service_type == ServiceType.CV_PARSER:
        supported = configured = find_spec("pypdf") is not None
        providers = ["pypdf"] if configured else []
    elif cap.service_type == ServiceType.BROWSER:
        supported = configured = find_spec("playwright") is not None
        providers = ["playwright"] if configured else []
    elif cap.service_type == ServiceType.MODELS:
        supported = True
        settings = getattr(request.app.state, "settings", None)
        configured = bool(settings and settings.llm.api_key.strip())
        providers = ["configured model gateway"] if configured else []
    reason = (
        "NO_ADAPTER"
        if not supported
        else "USER_DISABLED"
        if not cap.enabled
        else "CONFIGURATION_REQUIRED"
        if not configured
        else "PROVIDER_UNHEALTHY"
        if cap.error_message
        else None
    )
    healthy = None if cap.last_tested_at is None else not bool(cap.error_message)
    # A basic liveness test can never verify form filling, submission or parsing
    # a candidate's CV. Only the bounded real search query attests to search.
    operational = bool(
        cap.enabled
        and configured
        and healthy
        and cap.service_type == ServiceType.SEARCH
        and cap.metadata.get("probe_type") == "functional"
    )
    status = (
        ConnectionStatus.DISCONNECTED
        if not cap.enabled
        else ConnectionStatus.NOT_CONFIGURED
        if not configured
        else ConnectionStatus.DEGRADED
        if cap.error_message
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
            "authorized": bool(cap.enabled and configured and supported),
            "operational": operational,
            "reason": reason,
            "providers": providers,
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
            result.append(await _effective_response(cap, request))
        return result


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
        return await _effective_response(result, request)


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
        return await _effective_response(result, request)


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
