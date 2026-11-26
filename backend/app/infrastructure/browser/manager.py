"""BrowserManager: launch, persist context, promote to headed, close.

Deliberately plain Chromium with a dedicated profile directory.

What this module does **not** do, because the plan forbids it and because a
browser that lies about itself is one we cannot reason about:

* no stealth or fingerprint plugins;
* no `--disable-blink-features=AutomationControlled` and no user-agent override;
* no proxy rotation;
* no reuse of a personal Chrome profile.

A site that would rather we did not automate is free to detect us. The
compliance decision belongs to `EgressPolicy` and to the user, not to a layer
of deception here.

Headless is the default. Promotion to a headed window is the *supported* path
for an interrupt (OTP, CAPTCHA, MFA, consent): the run pauses, the user acts in
a real browser, and Playwright re-attaches to the same context.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.config.settings import BrowserSettings
from app.domain.common.errors import BlockedError, NeedsUserActionError, TransientError
from app.domain.common.ids import SessionId
from app.domain.ports import InterruptReason
from app.infrastructure.browser.routes import EgressPolicy, make_route_handler
from app.infrastructure.observability.metrics import (
    BROWSER_NAVIGATIONS,
    BROWSER_SESSIONS,
)

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)

#: Kept deliberately small and boring. Anything here is a behavioural change a
#: site could reasonably call automation, so nothing stealthy goes in it.
_CHROMIUM_ARGS: tuple[str, ...] = (
    "--disable-dev-shm-usage",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-background-networking",
)


@dataclass(slots=True)
class BrowserSessionInfo:
    """Observable state of one browser session."""

    session_id: SessionId
    is_headless: bool
    profile_dir: Path
    target_host: str
    allowed_hosts: frozenset[str]
    blocked_count: int = 0


class BrowserManager:
    """Owns Playwright's lifetime for one application run."""

    def __init__(
        self,
        settings: BrowserSettings,
        *,
        policy: EgressPolicy | None = None,
        session_id: SessionId | None = None,
    ) -> None:
        self._settings = settings
        self._policy = policy
        self._session_id = session_id or SessionId("session-unassigned")
        self._playwright: Any | None = None
        self._browser: Any | None = None
        self._context: Any | None = None
        self._page: Any | None = None
        self._is_headless = settings.headless
        self._persistent = False
        self._blocked: list[tuple[str, str, bool]] = []
        self._info: BrowserSessionInfo | None = None

    # -- properties --------------------------------------------------------

    @property
    def is_open(self) -> bool:
        return self._context is not None

    @property
    def page(self) -> Any:
        if self._page is None:
            raise TransientError("browser is not open")
        return self._page

    @property
    def context(self) -> Any:
        if self._context is None:
            raise TransientError("browser is not open")
        return self._context

    @property
    def policy(self) -> EgressPolicy:
        if self._policy is None:
            raise TransientError("browser has no egress policy")
        return self._policy

    @property
    def info(self) -> BrowserSessionInfo:
        if self._info is None:
            raise TransientError("browser is not open")
        return self._info

    @property
    def blocked_requests(self) -> list[tuple[str, str, bool]]:
        """`(reason, url, was_navigation)` for every refused request."""
        return list(self._blocked)

    # -- lifecycle ---------------------------------------------------------

    async def launch(
        self,
        *,
        target_host: str,
        storage_state: dict[str, Any] | None = None,
        persistent: bool = False,
    ) -> None:
        """Start Playwright and open a context on a dedicated profile.

        `storage_state` is an in-memory handoff used when an interrupted
        headless run is promoted to a visible window. It is never written to
        disk or logged.

        `persistent` binds the context to the profile directory itself, so
        cookies and site state survive the process. It is for the one caller
        that needs a session to outlive a run - the opt-in LinkedIn source's
        manual sign-in handoff - and it changes nothing else: same plain
        Chromium, same egress guard, same refusal to lie about itself.
        """
        if self.is_open:
            raise TransientError("browser is already open")

        from playwright.async_api import async_playwright

        profile_dir = self._settings.profile_dir
        profile_dir.mkdir(parents=True, exist_ok=True)

        self._playwright = await async_playwright().start()
        try:
            if persistent:
                # A persistent context is its own browser: there is no
                # `new_context` step and no in-memory `storage_state` handoff,
                # because the profile directory *is* the session.
                self._context = await self._playwright.chromium.launch_persistent_context(
                    user_data_dir=str(profile_dir),
                    headless=self._is_headless,
                    args=list(_CHROMIUM_ARGS),
                    slow_mo=self._settings.slow_mo_ms,
                    accept_downloads=False,
                    viewport={"width": 1440, "height": 900},
                )
                self._browser = None
            else:
                self._browser = await self._playwright.chromium.launch(
                    headless=self._is_headless,
                    args=list(_CHROMIUM_ARGS),
                    slow_mo=self._settings.slow_mo_ms,
                )
                context_options: dict[str, Any] = {
                    "accept_downloads": False,  # downloads disabled: an upload must be explicit
                    "viewport": {"width": 1440, "height": 900},
                }
                if storage_state is not None:
                    context_options["storage_state"] = storage_state
                self._context = await self._browser.new_context(**context_options)
            self._persistent = persistent
            self._context.set_default_timeout(self._settings.default_action_timeout_ms)
            self._context.set_default_navigation_timeout(self._settings.navigation_timeout_ms)
            # The guard is installed before any page exists, so the very first
            # request is already filtered.
            handler = make_route_handler(self.policy, on_decision=self._on_decision)
            await self._context.route("**/*", handler)  # type: ignore[arg-type]
            self._page = await self._context.new_page()
        except Exception as exc:  # clean up before re-raising
            await self.close()
            raise TransientError(f"failed to launch chromium: {exc}") from exc

        self._info = BrowserSessionInfo(
            session_id=self._session_id,
            is_headless=self._is_headless,
            profile_dir=profile_dir,
            target_host=target_host,
            allowed_hosts=frozenset(self.policy.allowed_hosts),
        )
        BROWSER_SESSIONS.labels(ats=target_host, headless=str(self._is_headless).lower()).inc()

    def _on_decision(self, decision: Any, is_navigation: bool) -> None:
        self._blocked.append((decision.reason.value, decision.url, is_navigation))
        if self._info is not None:
            self._info.blocked_count += 1

    async def close(self) -> None:
        """Close everything, tolerating a partially started launch."""
        errors: list[Exception] = []
        for closer in (
            getattr(self._context, "close", None),
            getattr(self._browser, "close", None),
            getattr(self._playwright, "stop", None),
        ):
            if closer is None:
                continue
            try:
                await closer()
            except Exception as exc:
                errors.append(exc)
        self._context = self._browser = self._playwright = self._page = None
        self._info = None
        if errors:
            # Surfaced, not swallowed: a browser that would not close leaks a
            # process and will block the next run.
            raise TransientError(f"browser shutdown was incomplete: {errors[0]}")

    async def __aenter__(self) -> BrowserManager:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        try:
            await self.close()
        except Exception as exc:
            # `close()` raises a `TransientError` when the shutdown was
            # incomplete, which means a browser process was leaked and the next
            # run can block on it. Suppressing it here would hide exactly that,
            # in the one place every session tears down.
            logger.warning(
                "browser shutdown was incomplete for session %s: %s",
                self._session_id,
                exc,
            )

    # -- navigation --------------------------------------------------------

    async def navigate(self, url: str) -> None:
        """Navigate, subject to the egress guard.

        A blocked URL raises before the browser is asked, so the failure is a
        clear policy refusal rather than a navigation timeout.
        """
        decision = self.policy.check(url)
        if not decision.allowed:
            BROWSER_NAVIGATIONS.labels(outcome="blocked").inc()
            raise BlockedError(
                f"blocked by egress policy: {decision.detail}",
                details={"url": url, "host": decision.host},
                rule=f"egress_{decision.reason_name}",
            )
        try:
            await self.page.goto(
                url, wait_until="domcontentloaded", timeout=self._settings.navigation_timeout_ms
            )
        except Exception as exc:
            BROWSER_NAVIGATIONS.labels(outcome="error").inc()
            raise TransientError(f"navigation to {url} failed: {exc}") from exc
        BROWSER_NAVIGATIONS.labels(outcome="ok").inc()

    # -- interrupts --------------------------------------------------------

    async def promote_to_headed(self) -> None:
        """Reopen the same profile in a visible window.

        The context is closed and recreated on the same profile directory and
        with the same allow-list. Nothing about the site's view of us changes
        except that a person can now see it - which is the point.
        """
        if not self.is_open:
            raise TransientError("browser is not open")
        if not self._is_headless:
            return

        info = self.info
        current_url = str(self.page.url)
        # Chromium cannot switch an existing process from headless to headed.
        # Capture the browser's temporary session state in memory before
        # reopening it, or a login/consent pause would lose its cookies and
        # local storage at exactly the moment the candidate needs to act.
        # A persistent context keeps its session in the profile directory, so
        # there is no in-memory state to carry across the reopen.
        storage_state = None if self._persistent else await self.context.storage_state()
        await self.close()
        self._is_headless = False
        self._session_id = info.session_id
        await self.launch(
            target_host=info.target_host,
            storage_state=storage_state,
            persistent=self._persistent,
        )
        if current_url and current_url != "about:blank":
            await self.navigate(current_url)

    async def require_user_action(self, reason: InterruptReason, *, prompt: str) -> None:
        """Pause for the candidate.

        Promotion happens automatically because an interrupt is unusable without
        a visible window: a CAPTCHA in a headless browser is a deadlock.
        """
        from app.infrastructure.observability.metrics import USER_INTERVENTIONS

        USER_INTERVENTIONS.labels(reason=reason.value).inc()
        await self.promote_to_headed()
        raise NeedsUserActionError(f"user action required: {reason.value}", prompt=prompt)


@dataclass(slots=True)
class BrowserManagerFactory:
    """Builds a manager per run. Registered in the plugin `Registry`."""

    settings: BrowserSettings
    sessions: dict[str, BrowserManager] = field(default_factory=dict)

    def build(
        self,
        *,
        target_host: str,
        session_id: SessionId,
        extra_hosts: set[str] | None = None,
    ) -> BrowserManager:
        """Create a manager with a per-run allow-list for `target_host`."""
        policy = EgressPolicy.for_run(
            target_host=target_host, extra_hosts=extra_hosts, settings=self.settings
        )
        manager = BrowserManager(self.settings, policy=policy, session_id=session_id)
        self.sessions[str(session_id)] = manager
        return manager

    async def close_all(self) -> None:
        for session_id, manager in list(self.sessions.items()):
            try:
                await manager.close()
            except Exception as exc:
                # Same rule as `__aexit__`: a shutdown that failed leaks a
                # browser process, and it must be observable even though every
                # other session still has to be closed.
                logger.warning(
                    "browser shutdown was incomplete for session %s: %s",
                    session_id,
                    exc,
                )
        self.sessions.clear()


__all__ = ["BrowserManager", "BrowserManagerFactory", "BrowserSessionInfo"]
