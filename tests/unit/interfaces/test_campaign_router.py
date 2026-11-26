"""The campaign HTTP contract preserves typed constraints and forbids forged grants."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from tests.fixtures.acceptance_app import FixtureSource
from tests.integration._persistent_uow import PersistentUnitOfWork

from app.domain.common.ids import CandidateId
from app.domain.ports import Principal
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.sources.registry import SourceRegistry
from app.interfaces.api.routers import campaigns
from app.interfaces.api.routers.assistant_tools import AssistantTools
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.unit


@pytest.fixture
def harness():
    app = FastAPI()
    app.include_router(campaigns.router)
    app.state.sources = SourceRegistry()
    app.state.sources.register_job_source(FixtureSource())
    shared = MemorySession()

    def factory():
        return PersistentUnitOfWork(shared)

    owner = CandidateId("campaign-owner")
    app.dependency_overrides[campaigns.get_uow] = factory
    app.dependency_overrides[get_principal] = lambda: Principal(
        candidate_id=owner, is_local=True
    )
    with TestClient(app) as client:
        yield client, app, factory, owner


def test_typed_query_snapshot_and_lifecycle_requires_the_current_revision(harness):
    client, _, _, _ = harness
    payload = {
        "query": "remote Python",
        "roles": ["Python"],
        "locations": [],
        "remote_scope": "global",
        "eligibility_country": "EG",
        "workplace_types": ["REMOTE"],
        "technologies": ["Python"],
    }
    created = client.post("/campaigns", json=payload)
    assert created.status_code == 201
    campaign = created.json()
    assert campaign["preferences"]["included_roles"] == ["Python"]
    assert campaign["preferences"]["remote_scope"] == "global"
    assert campaign["eligibility_country"] == "EG"
    assert campaign["preferences"]["workplace_types"] == ["REMOTE"]
    assert campaign["preferences"]["technologies"] == ["Python"]
    assert campaign["policy_version"] is None
    identity = campaign["id"]
    assert client.get("/campaigns").json() == [campaign]
    assert client.get(f"/campaigns/{identity}").json() == campaign
    assert (
        client.patch(
            f"/campaigns/{identity}", json={"status": "PAUSED", "expected_revision": 9}
        ).status_code
        == 409
    )
    paused = client.patch(
        f"/campaigns/{identity}", json={"status": "PAUSED", "expected_revision": 1}
    ).json()
    assert paused["revision"] == 2
    resumed = client.patch(
        f"/campaigns/{identity}", json={"status": "ACTIVE", "expected_revision": 2}
    ).json()
    assert resumed["revision"] == 3
    assert (
        client.patch(
            f"/campaigns/{identity}",
            json={"status": "CANCELLED", "expected_revision": 3},
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/campaigns/{identity}", json={"status": "ACTIVE", "expected_revision": 4}
        ).status_code
        == 409
    )


@pytest.mark.parametrize(
    "payload",
    [
        {"query": "   "},
        {"query": "Python", "roles": []},
        {"query": "Python", "source_names": ["invented"]},
        {"query": "Python", "submission_authorized": True},
    ],
)
def test_invalid_campaign_cannot_grant_authority_or_use_invented_sources(
    harness, payload
):
    client, _, _, _ = harness
    assert client.post("/campaigns", json=payload).status_code == 422
    assert client.get("/campaigns").json() == []
    assert client.get("/campaigns/missing").status_code == 404
    assert (
        client.patch(
            "/campaigns/missing", json={"status": "PAUSED", "expected_revision": 1}
        ).status_code
        == 404
    )


async def test_native_campaign_tools_return_json_safe_owned_evidence(harness):
    _, app, factory, owner = harness
    tools = AssistantTools(
        Request({"type": "http", "app": app}),
        SimpleNamespace(candidate_id=owner),
        factory,
    )
    created = await tools.execute("create_campaign", {"query": "Python"})
    json.dumps(created)  # Receipts must persist in JSONB without a custom encoder.
    observed = await tools.execute("inspect_campaign", {"campaign_id": created["id"]})
    assert observed == created
    assert (await tools.execute("list_campaigns", {}))["campaigns"] == [created]
