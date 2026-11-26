"""E2E / Integration tests for Plan 42 Automation Policy & Batch Application flows."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from tests.integration._persistent_uow import PersistentUnitOfWork

from app.domain.common.ids import DEFAULT_CANDIDATE_ID
from app.domain.ports import Principal
from app.infrastructure.auth.local_single_user import LocalSingleUserAuth
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.interfaces.api.app import create_app
from app.interfaces.api.routers import automation
from app.interfaces.api.routers.deps import get_principal

pytestmark = [pytest.mark.integration, pytest.mark.api]

PRINCIPAL = Principal(candidate_id=DEFAULT_CANDIDATE_ID, is_local=True)


@pytest.fixture
def app_client() -> TestClient:
    app = create_app(auth_provider=LocalSingleUserAuth())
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
        for job_id in ["job-uuid-1", "job-uuid-2", "job-uuid-3"]
    ]
    app.dependency_overrides[automation.get_uow] = lambda: PersistentUnitOfWork(shared)
    app.dependency_overrides[automation.get_task_uow] = lambda: (
        lambda: PersistentUnitOfWork(shared)
    )

    with TestClient(app) as client:
        yield client


def test_e2e_automation_policy_workflow(app_client: TestClient) -> None:
    # 1. Candidate visits /api/automation/policy and gets 404 (first run)
    resp = app_client.get("/api/automation/policy")
    assert resp.status_code == 404

    # 2. Preview candidate's search policy before committing
    preview_req = {
        "mode": "PREPARE_ONLY",
        "roles": ["Senior AI Engineer"],
        "locations": ["Berlin", "Remote"],
        "min_fit_score": 75,
        "max_apps_per_day": 5,
    }
    preview_resp = app_client.post("/api/automation/policy/preview", json=preview_req)
    assert preview_resp.status_code == 200
    assert "Senior AI Engineer" in preview_resp.json()["filters_summary"]

    # 3. Candidate confirms policy (creates version 1)
    create_resp = app_client.post("/api/automation/policy", json=preview_req)
    assert create_resp.status_code == 200
    policy = create_resp.json()
    assert policy["policy_version"] == 1
    assert policy["mode"] == "PREPARE_ONLY"
    assert policy["is_active"] is True
    assert (
        policy["allows_auto_submit"] is False
    )  # BATCH_CONFIRMED never unattended auto-submits

    # 4. Modifying policy creates version 2
    update_req = {
        **preview_req,
        "min_fit_score": 85,
        "schedule": "0 9 * * 1-5",
    }
    update_resp = app_client.post("/api/automation/policy", json=update_req)
    assert update_resp.status_code == 200
    assert update_resp.json()["policy_version"] == 2
    assert update_resp.json()["min_fit_score"] == 85
    assert update_resp.json()["schedule"] == "0 9 * * 1-5"

    # 5. Candidate pauses schedule
    pause_resp = app_client.post("/api/automation/policy/pause")
    assert pause_resp.status_code == 200
    assert pause_resp.json()["schedule"] is None

    # 6. Candidate revokes consent
    revoke_resp = app_client.delete("/api/automation/policy/revoke")
    assert revoke_resp.status_code == 200
    assert revoke_resp.json()["is_active"] is False


def test_e2e_batch_application_workflow(app_client: TestClient) -> None:
    # 1. Candidate selects 3 jobs to apply in batch
    job_ids = ["job-uuid-1", "job-uuid-2", "job-uuid-3"]
    idemp_key = "idemp-e2e-batch-99"

    start_resp = app_client.post(
        "/api/automation/batches",
        json={
            "job_ids": job_ids,
            "idempotency_key": idemp_key,
            "mode": "REVIEW_EACH",
        },
    )
    assert start_resp.status_code == 200
    batch = start_resp.json()
    batch_id = batch["id"]
    assert batch["total"] == 3
    assert batch["mode"] == "REVIEW_EACH"

    # 2. Idempotency test: duplicate call produces identical batch
    duplicate_resp = app_client.post(
        "/api/automation/batches",
        json={
            "job_ids": job_ids,
            "idempotency_key": idemp_key,
            "mode": "REVIEW_EACH",
        },
    )
    assert duplicate_resp.status_code == 200
    assert duplicate_resp.json()["id"] == batch_id

    # 3. Query items
    items_resp = app_client.get(f"/api/automation/batches/{batch_id}/items")
    assert items_resp.status_code == 200
    items = items_resp.json()["items"]
    assert len(items) == 3

    # 4. List batches shows the batch
    list_resp = app_client.get("/api/automation/batches")
    assert list_resp.status_code == 200
    assert any(b["id"] == batch_id for b in list_resp.json()["items"])

    # 5. Cancel batch
    cancel_resp = app_client.post(f"/api/automation/batches/{batch_id}/cancel")
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "CANCELLED"


@pytest.mark.parametrize("mode", ["BATCH_CONFIRMED", "AUTO_CONFIRMED"])
def test_unsupported_mode_is_rejected_at_every_creation_boundary(app_client, mode):
    capabilities = app_client.get("/api/automation/capabilities").json()
    assert capabilities["supports_unattended_submission"] is False
    for path in ["/api/automation/policy", "/api/automation/policy/preview"]:
        response = app_client.post(
            path, json={"mode": mode, "roles": ["Engineer"], "locations": ["Remote"]}
        )
        assert response.status_code == 422
    response = app_client.post(
        "/api/automation/batches",
        json={
            "mode": mode,
            "job_ids": ["job-uuid-1"],
            "idempotency_key": "unsupported-" + mode,
        },
    )
    assert response.status_code == 422
