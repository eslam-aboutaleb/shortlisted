"""Integration test for Assistant threads and multi-turn workflows."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.integration._persistent_uow import PersistentUnitOfWork

from app.domain.common.ids import DEFAULT_CANDIDATE_ID
from app.domain.ports import Principal
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import assistant, connections
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.integration

PRINCIPAL = Principal(candidate_id=DEFAULT_CANDIDATE_ID, is_local=True)


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.include_router(assistant.router, prefix="/api")
    app.include_router(connections.router, prefix="/api")
    register_exception_handlers(app)
    app.dependency_overrides[get_principal] = lambda: PRINCIPAL

    shared = MemorySession()
    app.dependency_overrides[assistant.get_uow] = lambda: PersistentUnitOfWork(shared)
    app.dependency_overrides[connections.get_uow] = lambda: PersistentUnitOfWork(shared)

    with TestClient(app) as test_client:
        yield test_client


def test_assistant_multi_turn_with_connections_verification(client: TestClient) -> None:
    # 1. Verify connections center is populated
    conn_resp = client.get("/api/connections")
    assert conn_resp.status_code == 200
    assert len(conn_resp.json()) >= 6

    # 2. Create assistant thread for candidate
    th_resp = client.post("/api/assistant/threads", json={"title": "Q4 Job Hunt"})
    assert th_resp.status_code == 201
    thread_id = th_resp.json()["id"]

    # 3. Candidate asks a question triggering answer memory & profile
    msg1_resp = client.post(
        f"/api/assistant/threads/{thread_id}/messages",
        json={
            "content": "What is my expected salary and notice period in profile?",
            "role": "USER",
            "provenance": "USER_AUTHORITATIVE",
        },
    )
    assert msg1_resp.status_code == 201
    reply1 = msg1_resp.json()
    assert reply1["role"] == "assistant"
    assert reply1["provenance"] == "TOOL_EVIDENCE"
    tool_names = [tc["tool_name"] for tc in reply1["tool_calls"]]
    assert "query_answer_memory" in tool_names

    # 4. Candidate follows up with job search instruction
    msg2_resp = client.post(
        f"/api/assistant/threads/{thread_id}/messages",
        json={
            "content": "Find open remote Engineering Manager positions",
            "role": "USER",
            "provenance": "USER_AUTHORITATIVE",
        },
    )
    assert msg2_resp.status_code == 201
    reply2 = msg2_resp.json()
    assert reply2["role"] == "assistant"
    tool_names2 = [tc["tool_name"] for tc in reply2["tool_calls"]]
    assert "search_jobs" in tool_names2

    # 5. Retrieve entire thread and check provenance and history order
    history_resp = client.get(f"/api/assistant/threads/{thread_id}/messages")
    assert history_resp.status_code == 200
    msgs = history_resp.json()
    assert len(msgs) == 4
    assert [m["role"] for m in msgs] == ["user", "assistant", "user", "assistant"]
    assert msgs[0]["provenance"] == "USER_AUTHORITATIVE"
    assert msgs[1]["provenance"] == "TOOL_EVIDENCE"
