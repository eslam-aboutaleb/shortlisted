"""Candidate-scoped connection preferences and real, bounded diagnostics."""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from app.domain.connections.capability import ConnectionCapability, ConnectionStatus, ServiceType
from app.domain.ports import JobQuery
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.routers.deps import Depends_principal
from app.interfaces.api.schemas.connections import (
    CompatibilityMatrixEntrySchema,
    ConnectionCapabilityResponse,
    ConnectionConfigureRequest,
    ConnectionTestResponse,
)

router = APIRouter(prefix="/connections", tags=["connections"])


def get_uow() -> SqlAlchemyUnitOfWork:
    return SqlAlchemyUnitOfWork()


Depends_uow = Depends(get_uow)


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


@router.get("", response_model=list[ConnectionCapabilityResponse])
@router.get("/", response_model=list[ConnectionCapabilityResponse])
async def list_connections(
    principal: Any = Depends_principal, uow: SqlAlchemyUnitOfWork = Depends_uow
) -> list[ConnectionCapabilityResponse]:
    async with uow:
        assert uow.repositories is not None
        stored = await uow.repositories.tool_connections.list_all(
            candidate_id=str(principal.candidate_id)
        )
        by_type = {c.service_type: c for c in stored}
        return [_to_response(by_type.get(st, _default(st))) for st in ServiceType]


@router.post("/{service_type}/configure", response_model=ConnectionCapabilityResponse)
async def configure_connection(
    service_type: ServiceType,
    body: ConnectionConfigureRequest,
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
        return _to_response(result)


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

        for source in get_sources(request):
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
    start = time.perf_counter()
    try:
        if not cap.enabled:
            raise ProbeUnavailableError("Connection is disabled; enable it before testing")
        message = await asyncio.wait_for(_probe(service_type, request), timeout=15)
        success = True
        cap.status = ConnectionStatus.CONNECTED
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
        return _to_response(result)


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
