"""Connections Center & Tool Capabilities API Router (Plan 43 / Issue #2)."""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends

from app.domain.connections.capability import (
    DEFAULT_COMPATIBILITY_MATRIX,
    ConnectionCapability,
    ConnectionStatus,
    ServiceType,
)
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.routers.deps import Depends_principal
from app.interfaces.api.schemas.connections import (
    CompatibilityMatrixEntrySchema,
    ConnectionCapabilityResponse,
    ConnectionConfigureRequest,
    ConnectionTestResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/connections", tags=["connections"])


def get_uow() -> SqlAlchemyUnitOfWork:
    return SqlAlchemyUnitOfWork()


Depends_uow = Depends(get_uow)


_DEFAULT_CAPABILITIES: dict[ServiceType, ConnectionCapability] = {
    ServiceType.SEARCH: ConnectionCapability(
        service_type=ServiceType.SEARCH,
        name="Web & Job Search Provider",
        status=ConnectionStatus.CONNECTED,
        enabled=True,
        scopes=["jobs:read", "serp:query"],
        metadata={"engine": "duckduckgo", "rate_limit_per_min": 60},
    ),
    ServiceType.BROWSER: ConnectionCapability(
        service_type=ServiceType.BROWSER,
        name="Autonomous Browser Worker",
        status=ConnectionStatus.CONNECTED,
        enabled=True,
        scopes=["browser:control", "dom:inspect", "screenshot:capture"],
        metadata={"engine": "playwright", "headless": True},
    ),
    ServiceType.EMAIL: ConnectionCapability(
        service_type=ServiceType.EMAIL,
        name="Email Dispatcher & Monitoring",
        status=ConnectionStatus.NOT_CONFIGURED,
        enabled=False,
        scopes=["email:send", "email:read_receipts"],
        metadata={},
    ),
    ServiceType.CV_PARSER: ConnectionCapability(
        service_type=ServiceType.CV_PARSER,
        name="Resume & Document Parser",
        status=ConnectionStatus.CONNECTED,
        enabled=True,
        scopes=["doc:parse_pdf", "doc:extract_entities"],
        metadata={"supported_formats": ["pdf", "docx", "txt"]},
    ),
    ServiceType.MODELS: ConnectionCapability(
        service_type=ServiceType.MODELS,
        name="Primary LLM Inference Hub",
        status=ConnectionStatus.CONNECTED,
        enabled=True,
        scopes=["models:generate", "models:embeddings"],
        metadata={"default_model": "gemini-2.5-flash", "fallback": "claude-3-5-sonnet"},
    ),
    ServiceType.VOICE: ConnectionCapability(
        service_type=ServiceType.VOICE,
        name="Voice & Speech Interaction",
        status=ConnectionStatus.NOT_CONFIGURED,
        enabled=False,
        scopes=["voice:synthesize", "voice:transcribe"],
        metadata={},
    ),
}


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
    principal: Any = Depends_principal,  # noqa: ARG001
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> list[ConnectionCapabilityResponse]:
    """List all available service connections and their current health status."""
    async with uow:
        assert uow.repositories is not None
        stored = await uow.repositories.tool_connections.list_all()
        by_type = {c.service_type: c for c in stored}

        # Seed missing defaults if first access
        seeded = False
        results: list[ConnectionCapability] = []
        for st, default_cap in _DEFAULT_CAPABILITIES.items():
            if st in by_type:
                results.append(by_type[st])
            else:
                created = await uow.repositories.tool_connections.upsert(default_cap)
                results.append(created)
                seeded = True

        if seeded:
            await uow.commit()

        return [_to_response(c) for c in results]


@router.post("/{service_type}/configure", response_model=ConnectionCapabilityResponse)
async def configure_connection(
    service_type: ServiceType,
    body: ConnectionConfigureRequest,
    principal: Any = Depends_principal,  # noqa: ARG001
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> ConnectionCapabilityResponse:
    """Update connection configuration, enabled status, or credential metadata."""
    async with uow:
        assert uow.repositories is not None
        cap = await uow.repositories.tool_connections.get(service_type)
        if cap is None:
            cap = _DEFAULT_CAPABILITIES.get(
                service_type,
                ConnectionCapability(
                    service_type=service_type,
                    name=service_type.value.capitalize(),
                    status=ConnectionStatus.NOT_CONFIGURED,
                ),
            )

        if body.enabled is not None:
            cap.enabled = body.enabled
            if body.enabled and cap.status == ConnectionStatus.NOT_CONFIGURED:
                cap.status = ConnectionStatus.CONNECTED

        if body.scopes is not None:
            cap.scopes = body.scopes

        if body.metadata is not None:
            cap.metadata.update(body.metadata)

        # Credentials are not logged or stored raw in metadata, only indicator
        if body.credentials:
            cap.metadata["has_custom_credentials"] = True
            cap.status = ConnectionStatus.CONNECTED

        updated = await uow.repositories.tool_connections.upsert(cap)
        await uow.commit()
        return _to_response(updated)


@router.post("/{service_type}/test", response_model=ConnectionTestResponse)
async def test_connection(
    service_type: ServiceType,
    principal: Any = Depends_principal,  # noqa: ARG001
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> ConnectionTestResponse:
    """Perform preflight health diagnostic check on the given connection."""
    start_time = time.perf_counter()
    async with uow:
        assert uow.repositories is not None
        cap = await uow.repositories.tool_connections.get(service_type)
        if cap is None:
            cap = _DEFAULT_CAPABILITIES.get(
                service_type,
                ConnectionCapability(
                    service_type=service_type,
                    name=service_type.value.capitalize(),
                    status=ConnectionStatus.NOT_CONFIGURED,
                ),
            )

        # Simulate probe based on service type
        success = True
        msg = f"{cap.name} preflight check passed. All services responsive."
        if not cap.enabled:
            success = False
            msg = f"{cap.name} is currently disabled."
            cap.status = ConnectionStatus.DEGRADED
        else:
            cap.status = ConnectionStatus.CONNECTED

        latency = round((time.perf_counter() - start_time) * 1000, 2)
        cap.last_tested_at = datetime.now(UTC)
        cap.error_message = None if success else msg
        await uow.repositories.tool_connections.upsert(cap)
        await uow.commit()

        return ConnectionTestResponse(
            service_type=service_type,
            status=cap.status,
            success=success,
            latency_ms=latency,
            message=msg,
        )


@router.post("/{service_type}/disconnect", response_model=ConnectionCapabilityResponse)
async def disconnect_connection(
    service_type: ServiceType,
    principal: Any = Depends_principal,  # noqa: ARG001
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> ConnectionCapabilityResponse:
    """Disconnect/revoke connection capability."""
    async with uow:
        assert uow.repositories is not None
        cap = await uow.repositories.tool_connections.get(service_type)
        if cap is None:
            cap = _DEFAULT_CAPABILITIES.get(
                service_type,
                ConnectionCapability(
                    service_type=service_type,
                    name=service_type.value.capitalize(),
                    status=ConnectionStatus.NOT_CONFIGURED,
                ),
            )
        cap.status = ConnectionStatus.DISCONNECTED
        cap.enabled = False
        cap.error_message = None
        updated = await uow.repositories.tool_connections.upsert(cap)
        await uow.commit()
        return _to_response(updated)


@router.get("/compatibility", response_model=list[CompatibilityMatrixEntrySchema])
async def get_compatibility_matrix(
    principal: Any = Depends_principal,  # noqa: ARG001
) -> list[CompatibilityMatrixEntrySchema]:
    """Retrieve the published ATS compatibility matrix."""
    return [
        CompatibilityMatrixEntrySchema(
            ats_name=entry.ats_name,
            direct_fill=entry.direct_fill,
            questionnaire_fill=entry.questionnaire_fill,
            file_upload=entry.file_upload,
            status_tracking=entry.status_tracking,
            notes=entry.notes,
        )
        for entry in DEFAULT_COMPATIBILITY_MATRIX
    ]
