"""Connection capabilities and compatibility matrix domain model (Issue #2 / Plan 43)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class ServiceType(StrEnum):
    SEARCH = "search"
    BROWSER = "browser"
    EMAIL = "email"
    CV_PARSER = "cv_parser"
    MODELS = "models"
    VOICE = "voice"
    BRAVE_SEARCH = "brave_search"
    PLAYWRIGHT_MCP = "playwright_mcp"
    WEBMCP = "webmcp"
    GITHUB = "github"
    DEVTOOLS = "devtools"


class ConnectionStatus(StrEnum):
    CONNECTED = "connected"
    AVAILABLE = "available"
    NOT_CONFIGURED = "not_configured"
    UNCONFIGURED = "unconfigured"
    CONNECTING = "connecting"
    EXPIRED = "expired"
    DEGRADED = "degraded"
    BLOCKED = "blocked"
    DISCONNECTED = "disconnected"


@dataclass
class ConnectionCapability:
    """Status and operational parameters for an external service/tool."""

    service_type: ServiceType
    name: str
    status: ConnectionStatus
    enabled: bool = True
    scopes: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    diagnostic_message: str = ""
    last_tested_at: datetime | None = None
    error_message: str | None = None


@dataclass(frozen=True, slots=True)
class ProviderPreference:
    """Account restrictions only; null scopes inherit the deployment's permissions."""

    service_type: ServiceType
    provider_id: str
    enabled: bool = True
    allowed_scopes: frozenset[str] | None = None
    revision: int = 0


@dataclass(frozen=True, slots=True)
class CompatibilityMatrixEntry:
    """Published operational capability for a supported job portal or ATS."""

    ats_name: str
    site_domain: str
    supported_operations: list[str]  # discover, read, fill, upload, submit, takeover
    verification_status: str  # verified | experimental | deprecated
    last_verified_date: str
    notes: str = ""
    direct_fill: bool = True
    questionnaire_fill: bool = True
    file_upload: bool = True
    status_tracking: bool = True


DEFAULT_COMPATIBILITY_MATRIX: tuple[CompatibilityMatrixEntry, ...] = (
    CompatibilityMatrixEntry(
        ats_name="Greenhouse",
        site_domain="boards.greenhouse.io",
        supported_operations=["discover", "read", "fill", "upload", "submit", "takeover"],
        verification_status="verified",
        last_verified_date="2026-10-15",
        notes="Standard multipart and iframe form support verified with receipt evidence.",
        direct_fill=True,
        questionnaire_fill=True,
        file_upload=True,
        status_tracking=True,
    ),
    CompatibilityMatrixEntry(
        ats_name="Lever",
        site_domain="jobs.lever.co",
        supported_operations=["discover", "read", "fill", "upload", "submit", "takeover"],
        verification_status="verified",
        last_verified_date="2026-10-15",
        notes="Direct file upload and standard custom questions supported.",
        direct_fill=True,
        questionnaire_fill=True,
        file_upload=True,
        status_tracking=True,
    ),
    CompatibilityMatrixEntry(
        ats_name="Ashby",
        site_domain="jobs.ashbyhq.com",
        supported_operations=["discover", "read", "fill", "upload", "submit", "takeover"],
        verification_status="verified",
        last_verified_date="2026-10-12",
        notes="Dynamic JS fields and resume extraction verified.",
        direct_fill=True,
        questionnaire_fill=True,
        file_upload=True,
        status_tracking=True,
    ),
    CompatibilityMatrixEntry(
        ats_name="Workday",
        site_domain="myworkdayjobs.com",
        supported_operations=["discover", "read", "fill", "takeover"],
        verification_status="experimental",
        last_verified_date="2026-10-10",
        notes="Multi-page application flow supported with mandatory takeover on login/SSO.",
        direct_fill=True,
        questionnaire_fill=True,
        file_upload=False,
        status_tracking=True,
    ),
    CompatibilityMatrixEntry(
        ats_name="BambooHR",
        site_domain="bamboohr.com",
        supported_operations=["discover", "read", "fill", "upload", "submit", "takeover"],
        verification_status="verified",
        last_verified_date="2026-10-08",
        notes="Single-page application forms fully supported.",
        direct_fill=True,
        questionnaire_fill=True,
        file_upload=True,
        status_tracking=True,
    ),
    CompatibilityMatrixEntry(
        ats_name="SmartRecruiters",
        site_domain="jobs.smartrecruiters.com",
        supported_operations=["discover", "read", "fill", "upload", "takeover"],
        verification_status="experimental",
        last_verified_date="2026-10-05",
        notes="Easy-apply forms supported; external redirect requires takeover.",
        direct_fill=True,
        questionnaire_fill=False,
        file_upload=True,
        status_tracking=False,
    ),
)
