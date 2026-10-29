"""Schemas for Tools & Connections Center (Plan 43 / Issue #2)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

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
    configuration_mode: str = "restart_required"
    test_only: bool = False


class ConnectionConfigureRequest(BaseModel):
    enabled: bool | None = None
    scopes: list[str] | None = None
    credentials: dict[str, str] | None = None
    metadata: dict[str, Any] | None = None


class ParserFunctionalTestRequest(BaseModel):
    resume_id: UUID
    expected_fields: list[
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    ] = Field(min_length=1, max_length=8)


class ConnectionTestResponse(BaseModel):
    service_type: ServiceType
    status: ConnectionStatus
    success: bool
    latency_ms: float
    message: str
    test_only: bool = False
    inspected_fields: int | None = None
    filled_fields: int | None = None
    submission_attempts: int | None = None
    external_requests: int | None = None
    probe_type: str | None = None
    provenance: str | None = None
    scope: str | None = None
    provider: str | None = None
    observed_at: datetime | None = None


class CompatibilityMatrixEntrySchema(BaseModel):
    ats_name: str
    direct_fill: bool
    questionnaire_fill: bool
    file_upload: bool
    status_tracking: bool
    notes: str


class ProviderConfigureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    expected_revision: int = Field(ge=0)
    allowed_scopes: list[Annotated[str, StringConstraints(min_length=1, max_length=64)]] | None = (
        Field(default=None, max_length=32)
    )


class ProviderCapabilityResponse(BaseModel):
    service_type: ServiceType
    provider_id: str
    supported: bool
    configured: bool
    enabled: bool
    authorized: bool
    reason: str | None
    declared_scopes: list[str]
    allowed_scopes: list[str]
    revision: int
    test_only: bool
    configuration_mode: str
    healthy: bool | None = None
    operational: bool = False
