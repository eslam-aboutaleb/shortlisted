"""Unit tests for the `BrowserManager` lifecycle plumbing.

Chromium is replaced by a stub that fails to close, because the behaviour under
test is what happens *after* a failure: `close()` deliberately raises a
`TransientError` naming an incomplete shutdown - a browser that would not close
leaks a process and blocks the next run - and both `__aexit__` and
`close_all` used to swallow that signal exactly where browsers normally tear
down. What is pinned here is that the reason survives.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from app.config.settings import BrowserSettings
from app.domain.common.errors import TransientError
from app.domain.common.ids import SessionId
from app.infrastructure.browser.manager import BrowserManager, BrowserManagerFactory

pytestmark = pytest.mark.unit


class _LeakyBrowserManager(BrowserManager):
    """A manager whose Chromium refuses to close."""

    def __init__(self, close_error: Exception | None = None) -> None:
        super().__init__(BrowserSettings(profile_dir=Path("/tmp/unused")))
        self.close_attempts = 0
        self._close_error = close_error or TransientError(
            "browser shutdown was incomplete"
        )

    async def close(self) -> None:
        self.close_attempts += 1
        raise self._close_error


def _factory(*managers: BrowserManager) -> BrowserManagerFactory:
    factory = BrowserManagerFactory(
        settings=BrowserSettings(profile_dir=Path("/tmp/unused"))
    )
    factory.sessions.update(
        {str(index): manager for index, manager in enumerate(managers)}
    )
    return factory


class TestContextExit:
    async def test_a_failed_close_is_logged_not_swallowed(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        manager = _LeakyBrowserManager()

        with caplog.at_level(logging.WARNING):
            await manager.__aexit__(None, None, None)

        assert manager.close_attempts == 1
        assert "browser shutdown was incomplete" in caplog.text

    async def test_the_exit_still_succeeds_so_the_run_can_report_its_own_error(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """`__aexit__` must not raise over the exception it is already
        unwinding: a teardown failure it suppresses is a leak to be reported,
        not a second exception to mask the first."""
        manager = _LeakyBrowserManager()

        await manager.__aexit__(
            RuntimeError, RuntimeError("the run already failed"), None
        )

        assert "browser shutdown was incomplete" in caplog.text

    async def test_a_clean_close_is_not_logged_as_a_problem(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        manager = BrowserManager(BrowserSettings(profile_dir=Path("/tmp/unused")))

        await manager.__aexit__(None, None, None)

        assert caplog.records == []


class TestCloseAll:
    async def test_every_session_is_attempted_even_when_one_fails_to_close(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        first = _LeakyBrowserManager()
        second = _LeakyBrowserManager()
        factory = _factory(first, second)

        with caplog.at_level(logging.WARNING):
            await factory.close_all()

        assert first.close_attempts == 1
        assert second.close_attempts == 1, "one leaked browser must not strand the rest"
        assert caplog.text.count("browser shutdown was incomplete for session") == 2
        assert factory.sessions == {}

    async def test_the_failing_session_is_named_in_the_warning(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        leaky = _LeakyBrowserManager()
        factory = BrowserManagerFactory(
            settings=BrowserSettings(profile_dir=Path("/tmp/unused"))
        )
        factory.sessions[str(SessionId("session-9"))] = leaky

        with caplog.at_level(logging.WARNING):
            await factory.close_all()

        assert "session-9" in caplog.text

    async def test_an_unexpected_error_is_logged_too(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Not every teardown failure is a `TransientError`: a stub that raises
        something else entirely is still a reason an operator needs."""
        manager = _LeakyBrowserManager(RuntimeError("playwright died"))
        factory = _factory(manager)

        with caplog.at_level(logging.WARNING):
            await factory.close_all()

        assert "playwright died" in caplog.text
