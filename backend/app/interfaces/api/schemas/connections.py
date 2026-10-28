"""Schemas for Tools & Connections Center (Plan 43 / Issue #2)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.domain.connections.capability import ConnectionStatus, ServiceType


class ConnectionCapabilityResponse(BaseModel):
    service_type: ServiceType
    name: str
    status: ConnectionStatus
    enabled: bool = True
    scopes: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    last_tested_at: datetime | None = None
    error_message: str | None = None
    supported: bool = False
    configured: bool = False
    healthy: bool | None = None
    authorized: bool = False
    operational: bool = False
    reason: str | None = None
    providers: list[str] = Field(default_factory=list)


class ConnectionConfigureRequest(BaseModel):
    enabled: bool | None = None
    scopes: list[str] | None = None
    credentials: dict[str, str] | None = None
    metadata: dict[str, Any] | None = None


class ConnectionTestResponse(BaseModel):
    service_type: ServiceType
    status: ConnectionStatus
    success: bool
    latency_ms: float
    message: str


class CompatibilityMatrixEntrySchema(BaseModel):
    ats_name: str
    direct_fill: bool
    questionnaire_fill: bool
    file_upload: bool
    status_tracking: bool
    notes: str
