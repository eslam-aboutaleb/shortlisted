"""Unit tests for tool connections capability domain models."""

from __future__ import annotations

import pytest

from app.domain.connections.capability import (
    DEFAULT_COMPATIBILITY_MATRIX,
    ConnectionCapability,
    ConnectionStatus,
    ServiceType,
)

pytestmark = pytest.mark.unit


def test_connection_capability_model() -> None:
    cap = ConnectionCapability(
        service_type=ServiceType.SEARCH,
        name="Web & Job Search",
        status=ConnectionStatus.CONNECTED,
        enabled=True,
        scopes=["jobs:read"],
        metadata={"engine": "duckduckgo"},
    )
    assert cap.service_type == ServiceType.SEARCH
    assert cap.status == ConnectionStatus.CONNECTED
    assert cap.enabled is True
    assert "jobs:read" in cap.scopes


def test_default_compatibility_matrix() -> None:
    matrix = DEFAULT_COMPATIBILITY_MATRIX
    assert len(matrix) >= 6
    ats_names = [e.ats_name for e in matrix]
    assert "Greenhouse" in ats_names
    assert "Lever" in ats_names
    assert "Ashby" in ats_names
    assert "Workday" in ats_names
    assert "BambooHR" in ats_names
    assert "SmartRecruiters" in ats_names

    greenhouse = next(e for e in matrix if e.ats_name == "Greenhouse")
    assert greenhouse.direct_fill is True
    assert greenhouse.questionnaire_fill is True
    assert greenhouse.file_upload is True
