"""Fixture results cannot grant live workflow scopes or hide revoked permission."""

from unittest.mock import AsyncMock

import pytest
from tests.unit.interfaces.test_connections_router import client as client

from app.application.connections.diagnostics import BrowserProbeResult
from app.domain.common.errors import BlockedError
from app.interfaces.api.routers import connections

pytestmark = pytest.mark.unit


@pytest.fixture
def probe(client, settings):
    client.app.state.settings = settings
    provider = AsyncMock()
    provider.run.return_value = BrowserProbeResult(True, 2, 2, 0, 0)
    client.app.dependency_overrides[connections.get_functional_browser_probe] = lambda: (
        provider
    )
    client.post("/api/connections/browser/configure", json={"enabled": True})
    return provider


def test_fixture_probe_records_test_only_provenance_without_workflow_grants(
    client, probe
):
    response = client.post("/api/connections/browser/functional-test")
    assert response.status_code == 200
    result = response.json()
    assert result["success"] is True
    assert result["test_only"] is True
    assert result["provenance"] == "local_ats_fixture"
    assert result["filled_fields"] == 2
    assert result["submission_attempts"] == result["external_requests"] == 0
    cap = next(
        c
        for c in client.get("/api/connections").json()
        if c["service_type"] == "browser"
    )
    assert cap["metadata"]["test_only"] is True
    assert cap["metadata"]["probe_scope"] == "fixture_form_fill"
    assert cap["healthy"] is True
    assert cap["operational"] is False
    assert cap["scopes"] == []
    probe.run.assert_awaited_once()


def test_disabled_browser_never_invokes_functional_adapter(client, probe):
    client.post("/api/connections/browser/disconnect")
    assert client.post("/api/connections/browser/functional-test").status_code == 403
    probe.run.assert_not_awaited()


def test_failed_fixture_probe_is_degraded_and_errors_do_not_echo_provider_secrets(
    client, probe
):
    probe.run.side_effect = RuntimeError("fixture-secret-token")
    response = client.post("/api/connections/browser/functional-test")
    assert response.status_code == 200
    assert response.json()["success"] is False
    assert response.json()["status"] == "degraded"
    assert response.json()["filled_fields"] is None
    assert response.json()["submission_attempts"] is None
    cap = next(
        c
        for c in client.get("/api/connections").json()
        if c["service_type"] == "browser"
    )
    assert cap["healthy"] is False
    assert cap["operational"] is False
    assert "fixture-secret-token" not in str(cap) + response.text


def test_mid_probe_revocation_is_not_saved_as_degraded_health(client, probe):
    probe.run.side_effect = BlockedError("Disabled", rule="USER_DISABLED")
    response = client.post("/api/connections/browser/functional-test")
    assert response.status_code == 403
    cap = next(
        c
        for c in client.get("/api/connections").json()
        if c["service_type"] == "browser"
    )
    assert cap["last_tested_at"] is None
    assert cap["metadata"] == {}


@pytest.mark.parametrize(
    "result",
    [
        BrowserProbeResult(True, 2, 2, 1, 0),
        BrowserProbeResult(True, 2, 2, 0, 1),
        BrowserProbeResult(True, 0, 0, 0, 0),
        BrowserProbeResult(True, 1, 2, 0, 0),
    ],
)
def test_provider_success_cannot_override_contradictory_fixture_measurements(
    client, probe, result
):
    probe.run.return_value = result
    response = client.post("/api/connections/browser/functional-test")
    assert response.status_code == 200
    assert response.json()["success"] is False
    assert response.json()["status"] == "degraded"
