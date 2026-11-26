"""Unit tests for assistant thread and message HTTP endpoints."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.integration._persistent_uow import PersistentUnitOfWork

from app.domain.common.ids import DEFAULT_CANDIDATE_ID
from app.domain.ports import Principal
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import assistant
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.unit

PRINCIPAL = Principal(candidate_id=DEFAULT_CANDIDATE_ID, is_local=True)


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.include_router(assistant.router, prefix="/api")
    register_exception_handlers(app)
    app.dependency_overrides[get_principal] = lambda: PRINCIPAL

    shared = MemorySession()
    app.dependency_overrides[assistant.get_uow] = lambda: PersistentUnitOfWork(shared)

    with TestClient(app) as test_client:
        yield test_client


def test_create_and_list_threads(client: TestClient) -> None:
    # Initially empty
    resp = client.get("/api/assistant/threads")
    assert resp.status_code == 200
    assert resp.json() == []

    # Create thread
    payload = {"title": "Staff Engineer Search", "campaign_id": "eu_remote_2026"}
    create_resp = client.post("/api/assistant/threads", json=payload)
    assert create_resp.status_code == 201
    created_data = create_resp.json()
    assert created_data["title"] == "Staff Engineer Search"
    assert created_data["campaign_id"] == "eu_remote_2026"
    assert "id" in created_data

    # List threads
    list_resp = client.get("/api/assistant/threads")
    assert list_resp.status_code == 200
    threads = list_resp.json()
    assert len(threads) == 1
    assert threads[0]["id"] == created_data["id"]


def test_post_message_and_receive_assistant_reply(client: TestClient) -> None:
    # Create thread
    create_resp = client.post("/api/assistant/threads", json={"title": "New Chat"})
    assert create_resp.status_code == 201
    thread_id = create_resp.json()["id"]

    # Post user message with job search trigger
    msg_payload = {
        "content": "Can you search for backend lead jobs in Berlin?",
        "role": "USER",
        "provenance": "USER_AUTHORITATIVE",
    }
    msg_resp = client.post(
        f"/api/assistant/threads/{thread_id}/messages", json=msg_payload
    )
    assert msg_resp.status_code == 201
    reply_data = msg_resp.json()

    # The endpoint generates an assistant reply when a user message is posted
    assert reply_data["role"] == "assistant"
    assert reply_data["provenance"] == "INFERRED"
    assert reply_data["tool_calls"] == []
    assert "not configured" in reply_data["content"]

    # List messages in thread
    msgs_resp = client.get(f"/api/assistant/threads/{thread_id}/messages")
    assert msgs_resp.status_code == 200
    all_msgs = msgs_resp.json()
    assert len(all_msgs) == 2  # user message + assistant reply
    assert all_msgs[0]["role"] == "user"
    assert all_msgs[1]["role"] == "assistant"


def test_delete_thread(client: TestClient) -> None:
    create_resp = client.post(
        "/api/assistant/threads", json={"title": "Temporary Chat"}
    )
    thread_id = create_resp.json()["id"]

    del_resp = client.delete(f"/api/assistant/threads/{thread_id}")
    assert del_resp.status_code == 204

    # Verify not found
    get_resp = client.get(f"/api/assistant/threads/{thread_id}")
    assert get_resp.status_code == 404


def test_capability_inventory_does_not_advertise_unconfigured_provider_actions(client):
    response = client.get("/api/assistant/capabilities")
    assert response.status_code == 200
    items = {item["name"]: item for item in response.json()}
    assert items["search_jobs"]["state"] == "unavailable"
    assert items["search_jobs"]["reason"] == "CONFIGURATION_REQUIRED"
    assert items["list_jobs"]["state"] == "available"
    assert items["voice"]["state"] == "unavailable"
