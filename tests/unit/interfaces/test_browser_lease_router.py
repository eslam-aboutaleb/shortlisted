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


@pytest.mark.parametrize("suffix", ["", "/takeover", "/handback"])
def test_foreign_or_missing_application_cannot_get_a_lease(client: TestClient, suffix: str) -> None:
    url = f"/api/applications/not-owned/browser/lease{suffix}"
    response = client.get(url) if not suffix else client.post(url, json={})
    assert response.status_code == 404


# --- an owned application with a live browser on this worker -------------------------------

import contextlib  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from typing import Any  # noqa: E402

from app.interfaces.api.routers import applications  # noqa: E402

OWNER = str(DEFAULT_CANDIDATE_ID)
APP = "app-1"
URL = "https://jobs.example/apply/1"


class Registry:
    def __init__(self, entry: Any) -> None:
        self.entry = entry

    def get(self, application_id: Any) -> Any:
        return self.entry

    @contextlib.asynccontextmanager
    async def submit_guard(self, application_id: Any):
        yield


class Adapter:
    def __init__(self, detected: bool = True) -> None:
        self.detected = detected
        self.extracted: list[int] = []

    async def detect_application(self, page: Any) -> bool:
        return self.detected

    async def extract_form(self, page: Any, *, step_index: int) -> None:
        self.extracted.append(step_index)


def make_entry(
    *, owner: str | None = None, page_url: str = URL, detected: bool = True, **meta: Any
) -> Any:
    checkpoint = SimpleNamespace(session_id="s1", url=URL, step_index=2)
    run = SimpleNamespace(
        checkpoint=checkpoint,
        driver=SimpleNamespace(page=SimpleNamespace(url=page_url)),
        adapter=Adapter(detected),
    )
    return SimpleNamespace(run=run, control_owner=owner, control_metadata=dict(meta))


@pytest.fixture
def live(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    state = SimpleNamespace(entry=make_entry(), resumed=[], pause=None)

    async def record(uow: Any, candidate: Any, application_id: str) -> Any:
        return object()

    async def pause(application_id: str, **kwargs: Any) -> Any:
        return state.pause

    async def resume(application_id: str, body: Any, **kwargs: Any) -> None:
        if state.resumed is None:
            raise RuntimeError("resume failed")
        state.resumed.append(body.token)

    monkeypatch.setattr(applications, "_record", record)
    monkeypatch.setattr(applications, "get_run_registry", lambda request: Registry(state.entry))
    monkeypatch.setattr(applications, "pause_application", pause)
    monkeypatch.setattr(applications, "resume_application", resume)
    monkeypatch.setattr(applications, "get_ids", lambda: None)
    monkeypatch.setattr(applications, "get_signer", lambda request: None)
    monkeypatch.setattr(applications, "get_clock", lambda: None)
    monkeypatch.setattr(applications, "get_spent_tokens", lambda request: None)
    return state


def lease(client: TestClient, action: str = "", **body: Any) -> Any:
    url = f"/api/applications/{APP}/browser/lease{action}"
    return client.get(url) if not action else client.post(url, json=body)


def test_an_application_with_no_live_browser_on_this_worker_is_a_conflict(
    client: TestClient, live: Any
) -> None:
    live.entry = None

    assert lease(client).status_code == 409


def test_the_lease_shows_the_agent_in_control_until_the_user_takes_over(
    client: TestClient, live: Any
) -> None:
    body = lease(client).json()

    assert body["state"] == "AGENT_EXCLUSIVE" and body["taken_over_by"] is None
    assert body["session_id"] == "s1" and body["last_checkpoint_url"] == URL
    assert body["checkpoint_verification_status"] == "PENDING"


def test_takeover_pauses_the_run_and_records_the_signed_resume_token(
    client: TestClient, live: Any
) -> None:
    live.pause = applications.PausePayload(
        kind="MANUAL", reason="r", prompt="p", resume_token="tok", step_index=2, url=URL, context={}
    )

    response = lease(client, "/takeover")

    assert response.status_code == 200 and response.json()["state"] == "USER_TAKEOVER"
    assert live.entry.control_owner == OWNER
    assert live.entry.control_metadata["resume_token"] == "tok"


def test_takeover_by_the_same_owner_again_changes_nothing(client: TestClient, live: Any) -> None:
    live.entry = make_entry(owner=OWNER)

    assert lease(client, "/takeover").json()["state"] == "USER_TAKEOVER"


def test_takeover_of_a_browser_another_owner_controls_is_refused(
    client: TestClient, live: Any
) -> None:
    live.entry = make_entry(owner="someone-else")

    assert lease(client, "/takeover").status_code == 409


def test_a_pause_that_does_not_produce_a_payload_refuses_the_takeover(
    client: TestClient, live: Any
) -> None:
    live.pause = {"not": "a payload"}

    assert lease(client, "/takeover").status_code == 409
    assert live.entry.control_owner is None


def test_handback_requires_the_takeover_a_token_and_an_explicit_verification(
    client: TestClient, live: Any
) -> None:
    assert lease(client, "/handback").status_code == 409  # never taken over

    live.entry = make_entry(owner=OWNER)
    assert lease(client, "/handback").status_code == 409  # no signed pause token

    live.entry = make_entry(owner=OWNER, resume_token="tok")
    assert lease(client, "/handback", verified=False).status_code == 409


def test_handback_is_refused_when_the_employer_origin_changed(
    client: TestClient, live: Any
) -> None:
    live.entry = make_entry(owner=OWNER, page_url="https://evil.example/x", resume_token="tok")

    response = lease(client, "/handback")

    assert response.status_code == 409 and "origin" in response.json()["detail"]
    assert live.resumed == []


def test_handback_is_refused_when_the_form_cannot_be_verified(
    client: TestClient, live: Any
) -> None:
    live.entry = make_entry(owner=OWNER, detected=False, resume_token="tok")

    response = lease(client, "/handback")

    assert response.status_code == 409 and "verified" in response.json()["detail"]


def test_a_verified_handback_re_reads_the_form_then_resumes_with_the_signed_token(
    client: TestClient, live: Any
) -> None:
    live.entry = make_entry(owner=OWNER, resume_token="tok")

    response = lease(client, "/handback")

    assert response.status_code == 200 and response.json()["state"] == "AGENT_EXCLUSIVE"
    assert response.json()["checkpoint_verification_status"] == "VERIFIED"
    assert live.entry.run.adapter.extracted == [2]
    assert live.resumed == ["tok"] and live.entry.control_owner is None


def test_a_failed_resume_gives_control_back_to_the_user(client: TestClient, live: Any) -> None:
    live.entry = make_entry(owner=OWNER, resume_token="tok")
    live.resumed = None

    with pytest.raises(RuntimeError):
        lease(client, "/handback")

    assert live.entry.control_owner == OWNER
