"""Unit tests for browser control lease endpoints."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.integration._persistent_uow import PersistentUnitOfWork

from app.domain.common.ids import DEFAULT_CANDIDATE_ID
from app.domain.ports import Principal
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import browser_lease
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.unit

PRINCIPAL = Principal(candidate_id=DEFAULT_CANDIDATE_ID, is_local=True)


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.include_router(browser_lease.router, prefix="/api")
    register_exception_handlers(app)
    app.dependency_overrides[get_principal] = lambda: PRINCIPAL

    shared = MemorySession()
    app.dependency_overrides[browser_lease.get_uow] = lambda: PersistentUnitOfWork(shared)

    with TestClient(app) as test_client:
        yield test_client


def test_browser_lease_lifecycle(client: TestClient) -> None:
    app_id = "test-app-001"

    # Initial state should be AGENT_EXCLUSIVE
    resp = client.get(f"/api/applications/{app_id}/browser/lease")
    assert resp.status_code == 200
    assert resp.json()["state"] == "AGENT_EXCLUSIVE"

    # User takeover
    takeover_resp = client.post(
        f"/api/applications/{app_id}/browser/lease/takeover",
        json={"user_id": "candidate_1", "reason": "Solving CAPTCHA challenge"},
    )
    assert takeover_resp.status_code == 200
    assert takeover_resp.json()["state"] == "USER_TAKEOVER"
    assert takeover_resp.json()["taken_over_by"] == "candidate_1"

    # Release back to agent
    handback_resp = client.post(
        f"/api/applications/{app_id}/browser/lease/handback",
        json={"verified": True, "notes": "CAPTCHA solved and verified"},
    )
    assert handback_resp.status_code == 200
    assert handback_resp.json()["state"] == "AGENT_EXCLUSIVE"
    assert handback_resp.json()["checkpoint_verification_status"] == "VERIFIED"
