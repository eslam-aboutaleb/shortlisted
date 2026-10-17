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


def test_configure_and_test_connection(client: TestClient) -> None:
    # Configure email connection
    cfg_resp = client.post(
        "/api/connections/email/configure",
        json={"enabled": True, "metadata": {"smtp_host": "smtp.gmail.com"}},
    )
    assert cfg_resp.status_code == 200
    cfg_data = cfg_resp.json()
    assert cfg_data["service_type"] == "email"
    assert cfg_data["enabled"] is True
    assert cfg_data["metadata"]["smtp_host"] == "smtp.gmail.com"

    # Test preflight
    test_resp = client.post("/api/connections/email/test")
    assert test_resp.status_code == 200
    test_data = test_resp.json()
    assert test_data["success"] is True
    assert test_data["status"] == "connected"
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
