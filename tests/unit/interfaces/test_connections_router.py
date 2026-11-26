"""Unit tests for tools and connections router."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.integration._persistent_uow import PersistentUnitOfWork

from app.domain.common.ids import DEFAULT_CANDIDATE_ID
from app.domain.ports import Principal
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import connections
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.unit

PRINCIPAL = Principal(candidate_id=DEFAULT_CANDIDATE_ID, is_local=True)


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.include_router(connections.router, prefix="/api")
    register_exception_handlers(app)
    app.dependency_overrides[get_principal] = lambda: PRINCIPAL

    shared = MemorySession()
    app.dependency_overrides[connections.get_uow] = lambda: PersistentUnitOfWork(shared)

    with TestClient(app) as test_client:
        yield test_client


def test_list_connections_seeds_defaults(client: TestClient) -> None:
    resp = client.get("/api/connections")
    assert resp.status_code == 200
    caps = resp.json()
    assert len(caps) >= 6
    types = [c["service_type"] for c in caps]
    assert "search" in types
    assert "browser" in types
    assert "cv_parser" in types
    assert "models" in types
    assert "email" in types
    assert "voice" in types
    assert "brave_search" in types
    assert "webmcp" in types
    assert "github" in types


def test_test_brave_search_and_github_connections(client: TestClient) -> None:
    # Test brave search preflight
    resp_brave = client.post("/api/connections/brave_search/test")
    assert resp_brave.status_code == 200
    assert resp_brave.json()["success"] is False
    assert resp_brave.json()["service_type"] == "brave_search"

    # Test github preflight
    resp_gh = client.post("/api/connections/github/test")
    assert resp_gh.status_code == 200
    assert resp_gh.json()["success"] is False
    assert resp_gh.json()["service_type"] == "github"


def test_configure_and_test_connection(client: TestClient) -> None:
    # Configure email connection
    cfg_resp = client.post(
        "/api/connections/email/configure",
        json={"enabled": True},
    )
    assert cfg_resp.status_code == 200
    cfg_data = cfg_resp.json()
    assert cfg_data["service_type"] == "email"
    assert cfg_data["enabled"] is True
    assert cfg_data["metadata"] == {}

    # Test preflight
    test_resp = client.post("/api/connections/email/test")
    assert test_resp.status_code == 200
    test_data = test_resp.json()
    assert test_data["success"] is False
    assert test_data["status"] == "degraded"
    assert test_data["latency_ms"] >= 0


def test_disconnect_connection(client: TestClient) -> None:
    resp = client.post("/api/connections/search/disconnect")
    assert resp.status_code == 200
    assert resp.json()["status"] == "disconnected"
    assert resp.json()["enabled"] is False


def test_get_ats_compatibility_matrix(client: TestClient) -> None:
    resp = client.get("/api/connections/compatibility")
    assert resp.status_code == 200
    matrix = resp.json()
    assert len(matrix) >= 6
    names = [e["ats_name"] for e in matrix]
    assert "Greenhouse" in names
    assert "Workday" in names


def test_enable_unconfigured_search_returns_setup_required(client: TestClient) -> None:
    response = client.post("/api/connections/search/configure", json={"enabled": True})
    assert response.status_code == 200
    data = response.json()
    assert data["configured"] is False
    assert data["authorized"] is False
    assert data["reason"] == "CONFIGURATION_REQUIRED"
    assert data["status"] == "not_configured"


def test_basic_parser_probe_does_not_verify_workflow(client: TestClient) -> None:
    client.post("/api/connections/cv_parser/configure", json={"enabled": True})
    response = client.post("/api/connections/cv_parser/test")
    assert response.json()["success"] is True
    cap = next(
        x
        for x in client.get("/api/connections").json()
        if x["service_type"] == "cv_parser"
    )
    assert cap["healthy"] is True
    assert cap["operational"] is False
    assert cap["status"] != "connected"
    assert cap["scopes"] == []
    assert cap["metadata"]["probe_type"] == "basic"


def test_no_adapter_cannot_become_connected(client: TestClient) -> None:
    cap = client.post("/api/connections/voice/configure", json={"enabled": True}).json()
    assert cap["supported"] is False
    assert cap["authorized"] is False
    assert cap["reason"] == "NO_ADAPTER"


def test_proxy_model_gateway_is_configured_without_a_local_provider_key(
    client, settings
):
    from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider

    client.app.state.settings = settings.model_copy(
        update={
            "llm": settings.llm.model_copy(
                update={"gateway_mode": "proxy", "api_key": ""}
            ),
        }
    )
    client.app.state.llm = FakeLLMProvider()
    cap = next(
        row
        for row in client.get("/api/connections").json()
        if row["service_type"] == "models"
    )
    assert cap["configured"] is True
    assert cap["authorized"] is True
    assert cap["operational"] is False
    assert cap["scopes"] == []


def test_configuration_failure_is_sanitized_and_not_reported_as_missing_setup(client):
    from app.application.connections.providers import CapabilityProviderFactory
    from app.domain.connections.capability import ServiceType

    async def failing():
        raise RuntimeError("private provider credential")

    factory = CapabilityProviderFactory()
    factory.register(
        ServiceType.SEARCH,
        "fixture",
        builder=object,
        configured=failing,
        scopes=frozenset({"search"}),
    )
    client.app.state.capability_provider_factory = factory
    response = client.post("/api/connections/search/configure", json={"enabled": True})
    assert response.status_code == 200
    assert response.json()["reason"] == "PROVIDER_UNHEALTHY"
    assert response.json()["authorized"] is False
    assert "private provider credential" not in response.text
