"""The LinkedIn session handoff endpoints (opt-in, manual sign-in).

The router, the settings, the state file on disk and the credential
check are real. The headed browser is the boundary: a scripted stand-in
replaces `build_linkedin_browser`, because a visible LinkedIn window is
not something a unit test can open. Pinned here:

* with no credentials the source is off and nothing is opened;
* a state file that cannot be read is reported as an alert, not guessed;
* a successful sign-in clears the lock and cooldowns and stamps the time;
* a timed-out or failing handoff leaves the state alone and still closes
  the browser, and a second handoff cannot start while one is open;
* ending the session forgets it without touching anything else.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config.settings import Settings, load_settings
from app.domain.common.ids import DEFAULT_CANDIDATE_ID
from app.domain.ports import Principal
from app.infrastructure.sources.linkedin import LinkedInSourceState
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import linkedin_session
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.unit

PRINCIPAL = Principal(candidate_id=DEFAULT_CANDIDATE_ID, is_local=True)


class _Browser:
    """A scripted headed browser: records the handoff steps it was given."""

    def __init__(self, *, signed_in: bool = True, error: Exception | None = None) -> None:
        self.signed_in = signed_in
        self.error = error
        self.steps: list[str] = []
        self.timeout: float | None = None
        self.release = asyncio.Event()
        self.hold = False

    async def open(self) -> None:
        self.steps.append("open")
        if self.error is not None:
            raise self.error

    async def goto_feed(self) -> None:
        self.steps.append("goto_feed")

    async def wait_for_sign_in(self, *, timeout_seconds: float) -> bool:
        self.timeout = timeout_seconds
        if self.hold:
            await self.release.wait()
        return self.signed_in

    async def close(self) -> None:
        self.steps.append("close")


def _settings(profile_dir: Path, *, credentials: bool) -> Settings:
    linkedin: dict[str, Any] = {"profile_dir": profile_dir}
    if credentials:
        linkedin.update(email="operator@example.com", password="a-password")
    return load_settings(_env_file=None, environment="test", sources={"linkedin": linkedin})


def _client(settings: Settings) -> TestClient:
    app = FastAPI()
    app.include_router(linkedin_session.router, prefix="/api")
    register_exception_handlers(app)
    app.dependency_overrides[get_principal] = lambda: PRINCIPAL
    app.state.settings = settings
    return TestClient(app)


def _state_file(profile_dir: Path) -> Path:
    return LinkedInSourceState.path_for(profile_dir)


def _install(monkeypatch: pytest.MonkeyPatch, browser: _Browser) -> None:
    monkeypatch.setattr(linkedin_session, "build_linkedin_browser", lambda *_a, **_k: browser)


def test_status_without_credentials_says_the_source_is_off(tmp_path: Path) -> None:
    with _client(_settings(tmp_path, credentials=False)) as client:
        body = client.get("/api/sources/linkedin/session").json()
    assert body["opt_in"] is False
    assert body["session_established_at"] is None
    assert body["locked"] is False
    assert body["health"] == "ok"


def test_status_reports_the_saved_session_and_lock(tmp_path: Path) -> None:
    state = LinkedInSourceState(
        session_established_at="2026-11-01T10:00:00+00:00",
        locked_until="2999-01-01T00:00:00+00:00",
        lock_reason="rate limited",
        health="alert",
    )
    state.save(_state_file(tmp_path))
    with _client(_settings(tmp_path, credentials=True)) as client:
        body = client.get("/api/sources/linkedin/session").json()
    assert body["opt_in"] is True
    assert body["session_established_at"] == "2026-11-01T10:00:00+00:00"
    assert body["locked"] is True
    assert body["lock_reason"] == "rate limited"
    assert body["health"] == "alert"


def test_an_unreadable_state_file_is_an_alert_and_is_not_guessed_at(tmp_path: Path) -> None:
    _state_file(tmp_path).write_text("{not json", encoding="utf-8")
    with _client(_settings(tmp_path, credentials=True)) as client:
        body = client.get("/api/sources/linkedin/session").json()
    assert body["health"] == "alert"
    assert "unreadable" in body["state_error"]
    assert body["session_established_at"] is None
    assert _state_file(tmp_path).read_text(encoding="utf-8") == "{not json"


def test_a_handoff_without_credentials_is_refused_and_opens_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = _Browser()
    _install(monkeypatch, browser)
    with _client(_settings(tmp_path, credentials=False)) as client:
        response = client.post("/api/sources/linkedin/session")
    assert response.status_code == 409
    assert "off" in response.json()["detail"]
    assert browser.steps == []


def test_a_signed_in_handoff_clears_the_lock_and_stamps_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    LinkedInSourceState(
        locked_until="2999-01-01T00:00:00+00:00",
        lock_reason="checkpoint",
        cooldown_step=3,
        health="alert",
        seen={"job-1": "2026-10-01"},
    ).save(_state_file(tmp_path))
    browser = _Browser(signed_in=True)
    _install(monkeypatch, browser)
    with _client(_settings(tmp_path, credentials=True)) as client:
        response = client.post("/api/sources/linkedin/session")
        assert response.status_code == 202
        assert "Sign in there" in response.json()["detail"]
        client.portal.call(client.app.state.linkedin_handoff.__await__)  # type: ignore[union-attr]

    saved = json.loads(_state_file(tmp_path).read_text(encoding="utf-8"))
    assert saved["session_established_at"]
    assert saved["lock_reason"] is None
    assert saved["locked_until"] is None
    assert saved["cooldown_step"] == 0
    assert saved["health"] == "ok"
    assert saved["seen"] == {"job-1": "2026-10-01"}
    assert browser.steps == ["open", "goto_feed", "close"]
    assert browser.timeout == 600.0


def test_a_handoff_that_times_out_changes_nothing_and_still_closes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = _Browser(signed_in=False)
    _install(monkeypatch, browser)
    with _client(_settings(tmp_path, credentials=True)) as client:
        assert client.post("/api/sources/linkedin/session").status_code == 202
        client.portal.call(client.app.state.linkedin_handoff.__await__)  # type: ignore[union-attr]
    assert not _state_file(tmp_path).exists()
    assert browser.steps[-1] == "close"


def test_a_failing_handoff_is_contained_and_the_browser_is_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    browser = _Browser(error=RuntimeError("window refused to open"))
    _install(monkeypatch, browser)
    with _client(_settings(tmp_path, credentials=True)) as client:
        assert client.post("/api/sources/linkedin/session").status_code == 202
        client.portal.call(client.app.state.linkedin_handoff.__await__)  # type: ignore[union-attr]
    assert "linkedin session handoff failed" in caplog.text
    assert browser.steps == ["open", "close"]
    assert not _state_file(tmp_path).exists()


def test_a_second_handoff_cannot_start_while_a_window_is_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = _Browser(signed_in=False)
    browser.hold = True
    _install(monkeypatch, browser)
    with _client(_settings(tmp_path, credentials=True)) as client:
        assert client.post("/api/sources/linkedin/session").status_code == 202
        second = client.post("/api/sources/linkedin/session")
        assert second.status_code == 409
        assert "already open" in second.json()["detail"]
        browser.release.set()
        client.portal.call(client.app.state.linkedin_handoff.__await__)  # type: ignore[union-attr]


def test_ending_the_session_forgets_only_the_session(tmp_path: Path) -> None:
    LinkedInSourceState(
        session_established_at="2026-11-01T10:00:00+00:00", seen={"job-1": "x"}
    ).save(_state_file(tmp_path))
    with _client(_settings(tmp_path, credentials=True)) as client:
        response = client.delete("/api/sources/linkedin/session")
        status = client.get("/api/sources/linkedin/session").json()
    assert response.status_code == 200
    assert "forgotten" in response.json()["detail"]
    assert status["session_established_at"] is None
    saved = json.loads(_state_file(tmp_path).read_text(encoding="utf-8"))
    assert saved["seen"] == {"job-1": "x"}
