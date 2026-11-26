"""Browser tests: launch, egress guard, headed promotion.

These run real Chromium against the local fake ATS. Nothing here touches the
internet: the egress guard is asserted by trying to reach the addresses it must
refuse, and the fixture page is served from loopback on an allowed port.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from app.config.settings import BrowserSettings
from app.domain.common.errors import BlockedError, NeedsUserActionError, TransientError
from app.domain.common.ids import SessionId
from app.domain.ports import InterruptReason
from app.infrastructure.browser.manager import BrowserManager, BrowserManagerFactory
from app.infrastructure.browser.routes import DenialReason, EgressPolicy

pytestmark = [pytest.mark.browser, pytest.mark.slow]


def _browser_settings(tmp_path: Path, *, port: int) -> BrowserSettings:
    return BrowserSettings(
        headless=True,
        user_data_dir=tmp_path / "browser",
        profile_dir=tmp_path / "browser" / "profile",
        always_allowed_hosts=["localhost", "127.0.0.1"],
        allowed_local_ports=[str(port)],
        navigation_timeout_ms=15_000,
        default_action_timeout_ms=5_000,
    )


@pytest.fixture
async def fake_ats() -> AsyncIterator[str]:
    """The local fake ATS, on a port the OS picks and this test then holds."""
    from tests.fake_ats.server import serve_fake_ats

    with serve_fake_ats() as base_url:
        yield base_url


@pytest.fixture
def fake_ats_port(fake_ats: str) -> int:
    """The port the fake ATS actually bound, for the allow-list."""
    from tests.fake_ats.server import port_of

    return port_of(fake_ats)


@pytest.fixture
def target_host(fake_ats_port: int) -> str:
    """The launch target every browser test below asks for.

    Naming the fake ATS by the port it really bound is what keeps the egress
    policy exact: the allow-list and the target cannot drift apart, because
    both are read off the same live server.
    """
    return f"127.0.0.1:{fake_ats_port}"


@pytest.fixture
async def manager(
    settings, tmp_path: Path, fake_ats_port: int
) -> AsyncIterator[BrowserManager]:
    browser_settings = _browser_settings(tmp_path, port=fake_ats_port)
    factory = BrowserManagerFactory(settings=browser_settings)
    instance = factory.build(
        target_host=f"127.0.0.1:{fake_ats_port}", session_id=SessionId("test-session")
    )
    try:
        yield instance
    finally:
        await factory.close_all()


# ---------------------------------------------------------------------------
# Pure policy (no browser needed, so it runs even where Chromium is absent)
# ---------------------------------------------------------------------------


class TestEgressPolicy:
    def test_allows_the_target_host(self) -> None:
        policy = EgressPolicy(allowed_hosts={"jobs.example.com"})
        assert policy.check("https://jobs.example.com/apply").allowed

    def test_denies_unknown_host_by_default(self) -> None:
        policy = EgressPolicy(allowed_hosts={"jobs.example.com"})
        decision = policy.check("https://evil.example.com/")
        assert not decision.allowed
        assert decision.reason is DenialReason.NOT_ALLOWED

    @pytest.mark.parametrize(
        "url",
        [
            "file:///etc/passwd",
            "ftp://example.com/x",
            "data:text/html,<script>1</script>",
            "javascript:alert(1)",
            "ws://example.com/socket",
            "about:blank",
        ],
    )
    def test_denies_every_non_http_scheme(self, url: str) -> None:
        policy = EgressPolicy(allowed_hosts={"example.com"})
        decision = policy.check(url)
        assert not decision.allowed, url
        assert decision.reason is DenialReason.SCHEME

    def test_denies_cloud_metadata(self) -> None:
        policy = EgressPolicy(allowed_hosts={"example.com"})
        decision = policy.check("http://169.254.169.254/latest/meta-data/")
        assert not decision.allowed
        assert decision.reason is DenialReason.LINK_LOCAL

    @pytest.mark.parametrize(
        "url",
        [
            "http://127.0.0.1:5432/",
            "http://localhost:5432/",
            "http://127.0.0.1:6379/",
            "http://localhost:6379/",
            "http://10.0.0.5/",
            "http://192.168.1.1/",
            "http://172.16.0.1/",
            "http://[::1]:5432/",
            "http://[fd00::1]/",
        ],
    )
    def test_denies_local_and_private_networks(self, url: str) -> None:
        """The documented case: `127.0.0.1:5432` must be unreachable."""
        policy = EgressPolicy(
            allowed_hosts={"example.com"},
            allowed_loopback_ports=frozenset({5173, 8000}),
        )
        decision = policy.check(url)
        assert not decision.allowed, url

    def test_loopback_is_granted_per_port_not_per_host(self) -> None:
        """A host-level localhost allowance would expose Postgres to a job page."""
        policy = EgressPolicy(
            allowed_hosts={"localhost"}, allowed_loopback_ports=frozenset({5173})
        )
        assert policy.check("http://localhost:5173/").allowed
        blocked = policy.check("http://localhost:5432/")
        assert not blocked.allowed
        assert blocked.reason is DenialReason.LOOPBACK

    def test_ipv4_mapped_metadata_address_is_caught(self) -> None:
        policy = EgressPolicy(allowed_hosts={"example.com"})
        assert not policy.check("http://[::ffff:169.254.169.254]/").allowed

    def test_malformed_url_is_denied_not_crashed(self) -> None:
        policy = EgressPolicy(allowed_hosts={"example.com"})
        for url in ("http://", "https://[bad", "not a url"):
            decision = policy.check(url)
            assert not decision.allowed, url

    def test_require_raises_with_the_rule_named(self) -> None:
        from app.domain.common.errors import BlockedError

        policy = EgressPolicy(allowed_hosts={"example.com"})
        with pytest.raises(BlockedError) as exc:
            policy.require("http://169.254.169.254/")
        assert exc.value.rule == "egress_link_local"

    def test_extra_hosts_extend_but_do_not_replace_the_allow_list(self) -> None:
        policy = EgressPolicy(allowed_hosts={"jobs.example.com"}).with_hosts(
            "cdn.example.com"
        )
        assert policy.check("https://cdn.example.com/a.png").allowed
        assert policy.check("https://jobs.example.com/apply").allowed
        assert not policy.check("https://other.example.com/").allowed

    def test_with_hosts_does_not_mutate_the_original(self) -> None:
        original = EgressPolicy(allowed_hosts={"a.example.com"})
        original.with_hosts("b.example.com")
        assert original.check("https://b.example.com/").allowed is False


# ---------------------------------------------------------------------------
# Real browser
# ---------------------------------------------------------------------------


class TestBrowserManager:
    async def test_launch_and_close(
        self, manager: BrowserManager, target_host: str
    ) -> None:
        await manager.launch(target_host=target_host)
        assert manager.is_open
        assert manager.info.is_headless is True
        assert manager.info.profile_dir.exists()
        await manager.close()
        assert not manager.is_open

    async def test_close_is_tolerant_and_repeatable(
        self, manager: BrowserManager, target_host: str
    ) -> None:
        await manager.launch(target_host=target_host)
        await manager.close()
        await manager.close()  # must not raise
        assert not manager.is_open

    async def test_double_launch_is_refused(
        self, manager: BrowserManager, target_host: str
    ) -> None:
        await manager.launch(target_host=target_host)
        with pytest.raises(TransientError):
            await manager.launch(target_host=target_host)
        await manager.close()

    async def test_page_before_launch_raises(self, manager: BrowserManager) -> None:
        with pytest.raises(TransientError):
            _ = manager.page

    async def test_navigates_to_an_allowed_page(
        self, manager: BrowserManager, fake_ats: str, target_host: str
    ) -> None:
        await manager.launch(target_host=target_host)
        try:
            await manager.navigate(fake_ats)
            assert "Senior Backend Engineer" in await manager.page.inner_text("h1")
        finally:
            await manager.close()

    async def test_navigate_refuses_a_blocked_url_before_the_browser_asks(
        self, manager: BrowserManager, target_host: str
    ) -> None:
        """A policy refusal must be a clear error, not a navigation timeout."""
        await manager.launch(target_host=target_host)
        try:
            with pytest.raises(BlockedError) as exc:
                await manager.navigate("http://169.254.169.254/latest/meta-data/")
            assert exc.value.rule == "egress_link_local"

            with pytest.raises(BlockedError):
                await manager.navigate("http://127.0.0.1:5432/")

            with pytest.raises(BlockedError):
                await manager.navigate("file:///etc/passwd")
        finally:
            await manager.close()

    async def test_a_page_script_cannot_reach_a_blocked_address(
        self, manager: BrowserManager, fake_ats: str, target_host: str
    ) -> None:
        """The guard is installed at context level, so `fetch` is filtered too."""
        await manager.launch(target_host=target_host)
        try:
            await manager.navigate(fake_ats)
            result = await manager.page.evaluate(
                """async () => {
                    try {
                        await fetch('http://127.0.0.1:5432/', {mode: 'no-cors'});
                        return 'reached';
                    } catch (e) {
                        return 'blocked';
                    }
                }"""
            )
            assert result == "blocked"
            assert any(
                "loopback" in reason for reason, _url, _nav in manager.blocked_requests
            ), manager.blocked_requests
        finally:
            await manager.close()

    async def test_subresource_to_a_blocked_host_is_aborted(
        self, manager: BrowserManager, target_host: str
    ) -> None:
        """An <img> pointing at metadata must not resolve."""
        await manager.launch(target_host=target_host)
        try:
            await manager.page.set_content(
                '<img id="probe" src="http://169.254.169.254/latest/meta-data/">'
            )
            await manager.page.wait_for_timeout(500)
            natural_width = await manager.page.evaluate(
                "document.getElementById('probe').naturalWidth"
            )
            assert natural_width == 0, "a blocked image must not load"
            assert manager.blocked_requests, "the guard did not record a decision"
        finally:
            await manager.close()

    async def test_profile_directory_is_dedicated_not_a_personal_profile(
        self, manager: BrowserManager, target_host: str
    ) -> None:
        await manager.launch(target_host=target_host)
        try:
            info = manager.info
            assert info.profile_dir.exists()
            assert "Default" not in {p.name for p in info.profile_dir.iterdir()}
        finally:
            await manager.close()

    async def test_interrupt_promotes_to_a_visible_window(
        self, manager: BrowserManager, target_host: str
    ) -> None:
        await manager.launch(target_host=target_host)
        try:
            with pytest.raises(NeedsUserActionError) as exc:
                await manager.require_user_action(
                    InterruptReason.CAPTCHA, prompt="Solve the CAPTCHA in the window"
                )
            assert exc.value.prompt == "Solve the CAPTCHA in the window"
            # A CAPTCHA in a headless browser is a deadlock, so promotion is
            # mandatory on any interrupt.
            assert manager.is_open
            assert manager.info.is_headless is False
        finally:
            await manager.close()

    async def test_promotion_keeps_the_allow_list(
        self, manager: BrowserManager, fake_ats: str, target_host: str
    ) -> None:
        await manager.launch(target_host=target_host)
        try:
            before = manager.info.allowed_hosts
            await manager.promote_to_headed()
            assert manager.info.is_headless is False
            assert manager.info.allowed_hosts == before
            await manager.navigate(fake_ats)
            assert "Senior Backend Engineer" in await manager.page.inner_text("h1")
        finally:
            await manager.close()
