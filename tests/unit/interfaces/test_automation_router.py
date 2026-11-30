"""Unit tests for the automation and batch execution router."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.integration._persistent_uow import PersistentUnitOfWork

from app.domain.common.ids import DEFAULT_CANDIDATE_ID
from app.domain.ports import Principal
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import automation
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.unit

PRINCIPAL = Principal(candidate_id=DEFAULT_CANDIDATE_ID, is_local=True)


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.include_router(automation.router, prefix="/api")
    register_exception_handlers(app)
    app.dependency_overrides[get_principal] = lambda: PRINCIPAL

    shared = MemorySession()
    from types import SimpleNamespace

    # The job repository must see candidate-owned records before batch enqueue.
    shared.committed["jobs"] = [
        {
            "id": job_id,
            "candidate_id": str(DEFAULT_CANDIDATE_ID),
            "record": SimpleNamespace(id=job_id),
        }
        for job_id in ["job-101", "job-102"]
    ]
    app.dependency_overrides[automation.get_uow] = lambda: PersistentUnitOfWork(shared)
    app.dependency_overrides[automation.get_task_uow] = lambda: lambda: PersistentUnitOfWork(shared)

    with TestClient(app) as test_client:
        yield test_client


def test_get_policy_returns_404_when_none(client: TestClient) -> None:
    response = client.get("/api/automation/policy")
    assert response.status_code == 404
    assert "No active automation policy" in response.json()["detail"]


def test_create_and_get_policy(client: TestClient) -> None:
    payload = {
        "mode": "REVIEW_EACH",
        "roles": ["Staff Engineer", "Tech Lead"],
        "locations": ["Remote", "London"],
        "min_fit_score": 75,
        "max_apps_per_run": 8,
        "max_apps_per_day": 4,
        "schedule": "0 10 * * *",
        "is_recurring_submit": False,
    }
    create_resp = client.post("/api/automation/policy", json=payload)
    assert create_resp.status_code == 200
    data = create_resp.json()
    assert data["mode"] == "REVIEW_EACH"
    assert data["policy_version"] == 1
    assert data["roles"] == ["Staff Engineer", "Tech Lead"]
    assert data["is_active"] is True
    assert data["allows_auto_submit"] is False

    # GET active policy
    get_resp = client.get("/api/automation/policy")
    assert get_resp.status_code == 200
    assert get_resp.json()["id"] == data["id"]
    assert get_resp.json()["policy_version"] == 1


def test_create_policy_bumps_version(client: TestClient) -> None:
    payload1 = {"mode": "REVIEW_EACH", "roles": ["Engineer"]}
    resp1 = client.post("/api/automation/policy", json=payload1)
    assert resp1.status_code == 200
    assert resp1.json()["policy_version"] == 1

    payload2 = {"mode": "PREPARE_ONLY", "roles": ["Principal Engineer"]}
    resp2 = client.post("/api/automation/policy", json=payload2)
    assert resp2.status_code == 200
    assert resp2.json()["policy_version"] == 2
    assert resp2.json()["mode"] == "PREPARE_ONLY"


def test_recurring_submit_rejected_without_auto_apply_mode(client: TestClient) -> None:
    payload = {
        "mode": "REVIEW_EACH",
        "is_recurring_submit": True,
    }
    resp = client.post("/api/automation/policy", json=payload)
    assert resp.status_code == 422
    assert "requires AUTO_APPLY_ELIGIBLE" in resp.json()["detail"]


def test_revoke_latest_policy_does_not_resurrect_or_reuse_an_old_version(
    client: TestClient,
) -> None:
    for expected in (1, 2):
        created = client.post("/api/automation/policy", json={"mode": "REVIEW_EACH"})
        assert created.json()["policy_version"] == expected
    assert client.delete("/api/automation/policy/revoke").status_code == 200
    assert client.get("/api/automation/policy").status_code == 404
    recreated = client.post("/api/automation/policy", json={"mode": "PREPARE_ONLY"})
    assert recreated.json()["policy_version"] == 3


def test_pause_and_revoke_policy(client: TestClient) -> None:
    payload = {
        "mode": "REVIEW_EACH",
        "schedule": "0 9 * * *",
    }
    client.post("/api/automation/policy", json=payload)

    # Pause schedule
    pause_resp = client.post("/api/automation/policy/pause")
    assert pause_resp.status_code == 200
    assert pause_resp.json()["schedule"] is None

    # Revoke policy
    revoke_resp = client.delete("/api/automation/policy/revoke")
    assert revoke_resp.status_code == 200
    assert revoke_resp.json()["is_active"] is False
    assert revoke_resp.json()["revoked_at"] is not None

    # After revoke, GET returns 404
    get_resp = client.get("/api/automation/policy")
    assert get_resp.status_code == 404


def test_policy_preview(client: TestClient) -> None:
    payload = {
        "mode": "REVIEW_EACH",
        "roles": ["Full Stack Engineer"],
        "locations": ["Berlin"],
        "min_fit_score": 80,
    }
    resp = client.post("/api/automation/policy/preview", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["mode"] == "REVIEW_EACH"
    assert "Full Stack Engineer" in data["filters_summary"]
    assert data["requires_recurring_consent"] is False


def test_batch_lifecycle_and_idempotency(client: TestClient) -> None:
    start_payload = {
        "job_ids": ["job-101", "job-102"],
        "idempotency_key": "idemp-batch-abc",
        "mode": "REVIEW_EACH",
    }
    # 1. Start batch
    resp1 = client.post("/api/automation/batches", json=start_payload)
    assert resp1.status_code == 200
    batch_data = resp1.json()
    batch_id = batch_data["id"]
    assert batch_data["status"] == "QUEUED"
    assert batch_data["total"] == 2

    # 2. Idempotent call with same key returns identical batch
    resp2 = client.post("/api/automation/batches", json=start_payload)
    assert resp2.status_code == 200
    assert resp2.json()["id"] == batch_id

    # 3. Get single batch
    get_resp = client.get(f"/api/automation/batches/{batch_id}")
    assert get_resp.status_code == 200
    assert get_resp.json()["id"] == batch_id

    # 4. Get batch items
    items_resp = client.get(f"/api/automation/batches/{batch_id}/items")
    assert items_resp.status_code == 200
    items = items_resp.json()["items"]
    assert len(items) == 2
    assert {i["job_id"] for i in items} == {"job-101", "job-102"}

    # 5. List batches
    list_resp = client.get("/api/automation/batches")
    assert list_resp.status_code == 200
    assert len(list_resp.json()["items"]) >= 1

    # 6. Pause batch
    pause_resp = client.post(f"/api/automation/batches/{batch_id}/pause")
    assert pause_resp.status_code == 200
    assert pause_resp.json()["status"] == "PAUSED"

    # 7. Cancel batch
    cancel_resp = client.post(f"/api/automation/batches/{batch_id}/cancel")
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "CANCELLED"


def _start(client: TestClient, key: str) -> str:
    response = client.post(
        "/api/automation/batches",
        json={"job_ids": ["job-101"], "idempotency_key": key, "mode": "REVIEW_EACH"},
    )
    assert response.status_code == 200
    return response.json()["id"]


def test_a_paused_batch_can_be_resumed_and_goes_back_in_the_queue(client: TestClient) -> None:
    batch_id = _start(client, "resume-key")
    assert client.post(f"/api/automation/batches/{batch_id}/pause").status_code == 200

    resumed = client.post(f"/api/automation/batches/{batch_id}/resume")

    assert resumed.status_code == 200 and resumed.json()["status"] == "QUEUED"


def test_only_a_paused_batch_can_be_resumed(client: TestClient) -> None:
    batch_id = _start(client, "not-paused-key")

    response = client.post(f"/api/automation/batches/{batch_id}/resume")

    assert response.status_code == 400 and "QUEUED" in response.json()["detail"]


def test_an_unknown_batch_is_not_found_for_every_action(client: TestClient) -> None:
    for action in ("resume", "pause", "cancel"):
        assert client.post(f"/api/automation/batches/nope/{action}").status_code == 404
    assert client.get("/api/automation/batches/nope").status_code == 404
