"""Lifecycle tests for `BrowserManager` against a scripted Playwright.

Playwright is the dependency boundary here: the stand-in records what the
manager asks of it, and the manager, its egress policy and its factory are
real. Real-Chromium behaviour is the browser suite's job. What is pinned:

* a launch installs the egress guard before the first page exists;
* a persistent launch uses the profile directory and no `new_context`;
* a failed launch cleans up and reports a transient error;
* a blocked URL never reaches the browser, and a failed navigation is
  transient;
* an interrupt promotes to a headed window on the same profile, carrying
  the in-memory session across, and ends in `NeedsUserActionError`.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import Any

import pytest

from app.config.settings import BrowserSettings
from app.domain.common.errors import BlockedError, NeedsUserActionError, TransientError
from app.domain.common.ids import SessionId
from app.domain.ports import InterruptReason
from app.infrastructure.browser.manager import BrowserManager, BrowserManagerFactory

pytestmark = pytest.mark.unit


class _Page:
    def __init__(self, goto_error: Exception | None = None) -> None:
        self.url = "about:blank"
        self.visited: list[tuple[str, dict[str, Any]]] = []
        self._goto_error = goto_error

    async def goto(self, url: str, **options: Any) -> None:
        if self._goto_error is not None:
            raise self._goto_error
        self.visited.append((url, options))
        self.url = url


class _Context:
    def __init__(self, world: _World, options: dict[str, Any]) -> None:
        self.world = world
        self.options = options
        self.timeouts: dict[str, int] = {}
        self.routes: list[str] = []
        self.pages_created = 0
        self.closed = False
        self.page = _Page(world.goto_error)

    def set_default_timeout(self, value: int) -> None:
        self.timeouts["action"] = value

    def set_default_navigation_timeout(self, value: int) -> None:
        self.timeouts["navigation"] = value

    async def route(self, pattern: str, handler: Any) -> None:
        assert self.pages_created == 0, "the guard must exist before any page"
        self.routes.append(pattern)

    async def new_page(self) -> _Page:
        self.pages_created += 1
        return self.page

    async def storage_state(self) -> dict[str, Any]:
        return {"cookies": [{"name": "session", "value": "kept"}]}

    async def close(self) -> None:
        self.closed = True


class _Browser:
    def __init__(self, world: _World, options: dict[str, Any]) -> None:
        self.world = world
        self.options = options
        self.closed = False

    async def new_context(self, **options: Any) -> _Context:
        context = _Context(self.world, options)
        self.world.contexts.append(context)
        return context

    async def close(self) -> None:
        self.closed = True


class _Chromium:
    def __init__(self, world: _World) -> None:
        self.world = world

    async def launch(self, **options: Any) -> _Browser:
        if self.world.launch_error is not None:
            raise self.world.launch_error
        browser = _Browser(self.world, options)
        self.world.browsers.append(browser)
        return browser

    async def launch_persistent_context(self, **options: Any) -> _Context:
        context = _Context(self.world, options)
        self.world.contexts.append(context)
        return context


class _Playwright:
    def __init__(self, world: _World) -> None:
        self.chromium = _Chromium(world)
        self.stopped = False

    async def stop(self) -> None:
        self.stopped = True


class _World:
    def __init__(self) -> None:
        self.launch_error: Exception | None = None
        self.goto_error: Exception | None = None
        self.browsers: list[_Browser] = []
        self.contexts: list[_Context] = []
        self.playwrights: list[_Playwright] = []

    def async_playwright(self) -> Any:
        playwright = _Playwright(self)
        self.playwrights.append(playwright)

        class _Starter:
            async def start(self_inner) -> _Playwright:  # noqa: N805
                return playwright

        return _Starter()


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> _World:
    fake = _World()
    module = types.ModuleType("playwright.async_api")
    module.async_playwright = fake.async_playwright  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "playwright.async_api", module)
    return fake


def _settings(tmp_path: Path, **over: Any) -> BrowserSettings:
    return BrowserSettings(profile_dir=tmp_path / "profile", **over)


def _manager(tmp_path: Path, **over: Any) -> BrowserManager:
    return BrowserManagerFactory(settings=_settings(tmp_path, **over)).build(
        target_host="lifecycle-fixture.test", session_id=SessionId("s-1")
    )


class TestProperties:
    def test_a_closed_manager_refuses_every_handle(self, tmp_path: Path) -> None:
        manager = BrowserManager(_settings(tmp_path))
        assert not manager.is_open
        for name in ("page", "context", "policy", "info"):
            with pytest.raises(TransientError):
                getattr(manager, name)
        assert manager.blocked_requests == []


class TestLaunch:
    async def test_a_launch_opens_a_guarded_context_and_a_page(
        self, tmp_path: Path, world: _World
    ) -> None:
        manager = _manager(tmp_path, slow_mo_ms=5)
        await manager.launch(target_host="lifecycle-fixture.test")

        context = world.contexts[0]
        assert manager.is_open
        assert (tmp_path / "profile").is_dir()
        assert context.routes == ["**/*"]
        assert context.timeouts == {"action": 10_000, "navigation": 30_000}
        assert context.options["accept_downloads"] is False
        assert "storage_state" not in context.options
        assert world.browsers[0].options["headless"] is True
        assert world.browsers[0].options["slow_mo"] == 5
        assert manager.info.target_host == "lifecycle-fixture.test"
        assert "lifecycle-fixture.test" in manager.info.allowed_hosts
        assert manager.page is context.page

    async def test_a_second_launch_is_refused(self, tmp_path: Path, world: _World) -> None:
        manager = _manager(tmp_path)
        await manager.launch(target_host="lifecycle-fixture.test")
        with pytest.raises(TransientError, match="already open"):
            await manager.launch(target_host="lifecycle-fixture.test")

    async def test_a_handed_off_session_state_reaches_the_new_context(
        self, tmp_path: Path, world: _World
    ) -> None:
        manager = _manager(tmp_path)
        state = {"cookies": [], "origins": []}
        await manager.launch(target_host="lifecycle-fixture.test", storage_state=state)
        assert world.contexts[0].options["storage_state"] == state

    async def test_a_persistent_launch_binds_the_profile_directory(
        self, tmp_path: Path, world: _World
    ) -> None:
        manager = _manager(tmp_path)
        await manager.launch(target_host="lifecycle-fixture.test", persistent=True)
        context = world.contexts[0]
        assert world.browsers == []
        assert context.options["user_data_dir"] == str(tmp_path / "profile")
        assert context.options["accept_downloads"] is False
        assert context.routes == ["**/*"]

    async def test_a_failed_launch_cleans_up_and_is_transient(
        self, tmp_path: Path, world: _World
    ) -> None:
        world.launch_error = RuntimeError("no chromium")
        manager = _manager(tmp_path)
        with pytest.raises(TransientError, match="failed to launch chromium: no chromium"):
            await manager.launch(target_host="lifecycle-fixture.test")
        assert not manager.is_open
        assert world.playwrights[0].stopped is True

    async def test_a_manager_without_a_policy_cannot_launch(
        self, tmp_path: Path, world: _World
    ) -> None:
        manager = BrowserManager(_settings(tmp_path))
        with pytest.raises(TransientError, match="egress policy"):
            await manager.launch(target_host="lifecycle-fixture.test")
        assert not manager.is_open


class TestClose:
    async def test_close_releases_everything_and_forgets_the_session(
        self, tmp_path: Path, world: _World
    ) -> None:
        manager = _manager(tmp_path)
        await manager.launch(target_host="lifecycle-fixture.test")
        await manager.close()
        assert world.contexts[0].closed
        assert world.browsers[0].closed
        assert world.playwrights[0].stopped
        assert not manager.is_open

    async def test_an_incomplete_close_is_reported_after_closing_the_rest(
        self, tmp_path: Path, world: _World
    ) -> None:
        manager = _manager(tmp_path)
        await manager.launch(target_host="lifecycle-fixture.test")

        async def refuse() -> None:
            raise RuntimeError("stuck")

        world.contexts[0].close = refuse  # type: ignore[method-assign]
        with pytest.raises(TransientError, match="incomplete: stuck"):
            await manager.close()
        assert world.browsers[0].closed
        assert world.playwrights[0].stopped

    async def test_the_context_manager_closes_on_exit(self, tmp_path: Path, world: _World) -> None:
        async with _manager(tmp_path) as manager:
            await manager.launch(target_host="lifecycle-fixture.test")
        assert world.contexts[0].closed


class TestNavigation:
    async def test_an_allowed_url_is_loaded_with_the_navigation_timeout(
        self, tmp_path: Path, world: _World
    ) -> None:
        manager = _manager(tmp_path)
        await manager.launch(target_host="lifecycle-fixture.test")
        await manager.navigate("https://lifecycle-fixture.test/apply")
        [(url, options)] = world.contexts[0].page.visited
        assert url == "https://lifecycle-fixture.test/apply"
        assert options == {"wait_until": "domcontentloaded", "timeout": 30_000}

    async def test_a_url_outside_the_allow_list_never_reaches_the_browser(
        self, tmp_path: Path, world: _World
    ) -> None:
        manager = _manager(tmp_path)
        await manager.launch(target_host="lifecycle-fixture.test")
        with pytest.raises(BlockedError) as caught:
            await manager.navigate("https://elsewhere.example.org/")
        assert caught.value.rule is not None
        assert caught.value.rule.startswith("egress_")
        assert world.contexts[0].page.visited == []

    async def test_a_navigation_failure_is_transient(self, tmp_path: Path, world: _World) -> None:
        world.goto_error = RuntimeError("timeout")
        manager = _manager(tmp_path)
        await manager.launch(target_host="lifecycle-fixture.test")
        with pytest.raises(TransientError, match=r"navigation to .* failed: timeout"):
            await manager.navigate("https://lifecycle-fixture.test/apply")

    async def test_a_refused_request_is_counted_on_the_session(
        self, tmp_path: Path, world: _World
    ) -> None:
        manager = _manager(tmp_path)
        await manager.launch(target_host="lifecycle-fixture.test")
        decision = manager.policy.check("https://elsewhere.example.org/x")
        manager._on_decision(decision, True)
        assert manager.info.blocked_count == 1
        [(reason, url, was_navigation)] = manager.blocked_requests
        assert url == "https://elsewhere.example.org/x"
        assert reason
        assert was_navigation is True


class TestInterrupts:
    async def test_promotion_reopens_headed_with_the_same_session_and_page(
        self, tmp_path: Path, world: _World
    ) -> None:
        manager = _manager(tmp_path)
        await manager.launch(target_host="lifecycle-fixture.test")
        await manager.navigate("https://lifecycle-fixture.test/apply")

        await manager.promote_to_headed()

        assert world.contexts[0].closed
        reopened = world.contexts[1]
        assert world.browsers[1].options["headless"] is False
        assert reopened.options["storage_state"] == {
            "cookies": [{"name": "session", "value": "kept"}]
        }
        assert reopened.page.visited[0][0] == "https://lifecycle-fixture.test/apply"
        assert manager.info.is_headless is False
        assert manager.info.session_id == SessionId("s-1")

    async def test_promotion_of_a_headed_browser_is_a_no_op(
        self, tmp_path: Path, world: _World
    ) -> None:
        manager = _manager(tmp_path, headless=False)
        await manager.launch(target_host="lifecycle-fixture.test")
        await manager.promote_to_headed()
        assert len(world.contexts) == 1

    async def test_promotion_of_a_closed_browser_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(TransientError, match="not open"):
            await _manager(tmp_path).promote_to_headed()

    async def test_a_persistent_session_is_reopened_on_the_profile(
        self, tmp_path: Path, world: _World
    ) -> None:
        manager = _manager(tmp_path)
        await manager.launch(target_host="lifecycle-fixture.test", persistent=True)
        await manager.promote_to_headed()
        reopened = world.contexts[1]
        assert reopened.options["headless"] is False
        assert reopened.options["user_data_dir"] == str(tmp_path / "profile")
        assert "storage_state" not in reopened.options

    async def test_an_interrupt_promotes_then_asks_the_candidate_to_act(
        self, tmp_path: Path, world: _World
    ) -> None:
        manager = _manager(tmp_path)
        await manager.launch(target_host="lifecycle-fixture.test")
        with pytest.raises(NeedsUserActionError) as caught:
            await manager.require_user_action(InterruptReason.CAPTCHA, prompt="Solve the check")
        assert "CAPTCHA" in str(caught.value)
        assert manager.info.is_headless is False
