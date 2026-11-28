"""Settings API contract tests.

GET reads the persisted search preferences; PATCH — and PUT, for
the day-one scaffold — replaces them. Every write carries the
version it was based on, so a stale client gets a 409 instead of
silently overwriting a newer edit.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from fastapi.testclient import TestClient

from app.application.settings.use_cases import BASELINE_VERSION
from app.config.settings import Settings
from app.domain.job_search.preferences import (
    DEFAULT_DISCOVER,
    DEFAULT_MAX_AGE_DAYS,
)
from app.infrastructure.db.uow import InMemoryUnitOfWork
from app.interfaces.api.app import create_app
from app.interfaces.api.routers.settings import get_uow

pytestmark = [pytest.mark.integration, pytest.mark.api]


@pytest.fixture
async def client(settings: Settings) -> AsyncIterator[TestClient]:
    """The settings router on the real app factory, over one shared UoW.

    The in-memory session lives inside the UoW, so a single UoW
    entered for the whole client is what makes a write in one
    request visible to the next. The factory registers the real
    router, so only the UoW dependency needs overriding here.
    """
    app = create_app(settings)

    uow = InMemoryUnitOfWork()

    async def override_uow() -> AsyncIterator[InMemoryUnitOfWork]:
        yield uow

    app.dependency_overrides[get_uow] = override_uow
    with TestClient(app) as test_client:
        async with uow:
            yield test_client


def test_get_returns_the_defaults_with_the_baseline_version(client: TestClient) -> None:
    response = client.get("/api/settings")
    assert response.status_code == 200
    body = response.json()
    assert body["version"] == BASELINE_VERSION
    assert body["included_roles"] == []
    assert body["excluded_roles"] == []
    assert body["locations"] == []
    assert body["remote_scope"] == "unknown"
    assert body["max_age_days"] == DEFAULT_MAX_AGE_DAYS
    assert body["require_disclosed_salary"] is False
    assert body["limits"]["discover"] == DEFAULT_DISCOVER


def test_patch_with_the_current_version_persists_the_preferences(
    client: TestClient,
) -> None:
    payload = {
        "version": BASELINE_VERSION,
        "included_roles": ["AI Backend"],
        "locations": ["Cairo"],
        "remote_scope": "country",
        "limits": {"discover": 10, "shortlist": 5, "prepare": 3, "submit": 2},
    }
    response = client.patch("/api/settings", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body["version"] == BASELINE_VERSION + 1
    assert body["included_roles"] == ["AI Backend"]
    assert body["locations"] == ["Cairo"]
    assert body["remote_scope"] == "country"
    assert body["limits"]["discover"] == 10

    # A second GET reflects the stored state.
    stored = client.get("/api/settings").json()
    assert stored["version"] == BASELINE_VERSION + 1
    assert stored["included_roles"] == ["AI Backend"]
    assert stored["locations"] == ["Cairo"]
    assert stored["limits"]["discover"] == 10


def test_patch_with_a_stale_version_is_a_409(client: TestClient) -> None:
    first = client.patch(
        "/api/settings", json={"version": BASELINE_VERSION, "locations": ["Cairo"]}
    )
    assert first.status_code == 200

    response = client.patch(
        "/api/settings", json={"version": BASELINE_VERSION, "locations": ["Giza"]}
    )
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "version_conflict"
    assert body["status"] == 409
    assert body["detail"]
    # The client can display what moved on, and re-read.
    assert body["expected"] == BASELINE_VERSION
    assert body["actual"] == BASELINE_VERSION + 1
    assert body["trace_id"]


def test_put_behaves_like_patch(client: TestClient) -> None:
    payload = {"version": BASELINE_VERSION, "technologies": ["postgres"]}
    response = client.put("/api/settings", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body["version"] == BASELINE_VERSION + 1
    assert body["technologies"] == ["postgres"]

    stored = client.get("/api/settings").json()
    assert stored["technologies"] == ["postgres"]
    assert stored["version"] == BASELINE_VERSION + 1


def test_an_invalid_field_is_a_422_naming_the_field(client: TestClient) -> None:
    response = client.patch(
        "/api/settings",
        json={"version": BASELINE_VERSION, "max_age_days": "not-a-number"},
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "request_invalid"
    fields = [error["field"] for error in body["errors"]]
    assert "body.max_age_days" in fields


def test_a_missing_version_is_a_422_naming_the_field(client: TestClient) -> None:
    response = client.patch("/api/settings", json={"locations": ["Cairo"]})
    assert response.status_code == 422
    fields = [error["field"] for error in response.json()["errors"]]
    assert "body.version" in fields


def test_every_response_carries_a_trace_id(client: TestClient) -> None:
    ok = client.get("/api/settings")
    assert ok.headers.get("X-Trace-Id")

    conflict = client.patch(
        "/api/settings", json={"version": BASELINE_VERSION + 99, "locations": ["Cairo"]}
    )
    assert conflict.status_code == 409
    assert conflict.headers.get("X-Trace-Id")
    assert conflict.json()["trace_id"]


def test_options_round_trip_and_submit_is_locked_without_autopilot(client: TestClient) -> None:
    before = client.get("/api/settings/options").json()
    assert all(feed["enabled"] for feed in before["feeds"])

    changed = client.patch(
        "/api/settings/options",
        json={"feeds": {"remoteok": False}, "mcp_scopes": {"discovery:write": False}},
    )
    assert changed.status_code == 200
    again = client.get("/api/settings/options").json()
    assert {f["name"]: f["enabled"] for f in again["feeds"]}["remoteok"] is False
    scopes = {s["scope"]: s for s in again["mcp"]["scopes"]}
    assert scopes["discovery:write"]["enabled"] is False
    assert scopes["applications:submit"] == {
        "scope": "applications:submit",
        "enabled": False,
        "locked": True,
    }

    refused = client.patch(
        "/api/settings/options", json={"mcp_scopes": {"applications:submit": True}}
    )
    assert refused.status_code == 422


@pytest.fixture
async def autopilot_client(settings: Settings) -> AsyncIterator[TestClient]:
    on = settings.model_copy(
        update={"autopilot": settings.autopilot.model_copy(update={"enabled": True})}
    )
    app = create_app(on)
    uow = InMemoryUnitOfWork()

    async def override_uow() -> AsyncIterator[InMemoryUnitOfWork]:
        yield uow

    app.dependency_overrides[get_uow] = override_uow
    with TestClient(app) as test_client:
        async with uow:
            yield test_client


def test_submit_scope_follows_the_autopilot_switch(autopilot_client: TestClient) -> None:
    def submit_row() -> dict:
        scopes = autopilot_client.get("/api/settings/options").json()["mcp"]["scopes"]
        return next(s for s in scopes if s["scope"] == "applications:submit")

    assert submit_row() == {"scope": "applications:submit", "enabled": True, "locked": False}

    off = autopilot_client.patch(
        "/api/settings/options", json={"mcp_scopes": {"applications:submit": False}}
    )
    assert off.status_code == 200
    assert submit_row()["enabled"] is False

    on = autopilot_client.patch(
        "/api/settings/options", json={"mcp_scopes": {"applications:submit": True}}
    )
    assert on.status_code == 200
    assert submit_row()["enabled"] is True
