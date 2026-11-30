"""The egress policy: what a job page may and may not reach.

Every refusal here protects something specific: the database on loopback,
cloud metadata on a link-local address, private networks, and anything the
run did not declare. The route handler is tested with a scripted route and
request, because it must abort and report, never raise into the page.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.config.settings import BrowserSettings
from app.domain.common.errors import BlockedError, PermanentError
from app.infrastructure.browser.routes import (
    DenialReason,
    EgressDecision,
    EgressPolicy,
    make_route_handler,
)

pytestmark = pytest.mark.unit


def _policy(**over: Any) -> EgressPolicy:
    return EgressPolicy(
        allowed_hosts={"jobs.example.com", "cdn.example.com"},
        allowed_loopback_ports=frozenset({8000}),
        **over,
    )


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("ftp://jobs.example.com/file", DenialReason.SCHEME),
        ("file:///etc/passwd", DenialReason.SCHEME),
        ("jobs.example.com/apply", DenialReason.SCHEME),
        ("https:///no-host", DenialReason.MALFORMED),
        ("https://[::1/", DenialReason.MALFORMED),
        ("http://169.254.169.254/latest/meta-data", DenialReason.LINK_LOCAL),
        ("http://[::ffff:169.254.169.254]/", DenialReason.LINK_LOCAL),
        ("http://127.0.0.2/", DenialReason.LOOPBACK),
        ("http://10.0.0.5/", DenialReason.PRIVATE),
        ("http://192.168.1.10/", DenialReason.PRIVATE),
        ("http://172.16.0.1/", DenialReason.PRIVATE),
        ("http://100.64.0.1/", DenialReason.PRIVATE),
        ("http://224.0.0.1/", DenialReason.PRIVATE),
        ("http://[fc00::1]/", DenialReason.PRIVATE),
        ("https://elsewhere.example.org/", DenialReason.NOT_ALLOWED),
        ("https://jobs.example.com.evil.example/", DenialReason.NOT_ALLOWED),
        ("http://localhost:5432/", DenialReason.LOOPBACK),
        ("http://127.0.0.1/", DenialReason.LOOPBACK),
        ("https://www.linkedin.com/jobs", DenialReason.AUTOMATION_PROHIBITED),
        ("https://linkedin.com/", DenialReason.AUTOMATION_PROHIBITED),
        ("https://media.linkedin.cn/x", DenialReason.AUTOMATION_PROHIBITED),
    ],
)
def test_a_request_the_run_did_not_earn_is_refused_with_its_reason(
    url: str, reason: DenialReason
) -> None:
    decision = _policy().check(url)
    assert not decision
    assert decision.allowed is False
    assert decision.reason is reason
    assert decision.reason_name == reason.value
    assert decision.detail


@pytest.mark.parametrize(
    "url",
    [
        "https://jobs.example.com/apply",
        "http://JOBS.example.com./apply",
        "https://cdn.example.com/app.js",
        "http://localhost:8000/health",
        "http://127.0.0.1:8000/",
    ],
)
def test_declared_hosts_and_allowed_loopback_ports_pass(url: str) -> None:
    decision = _policy().check(url)
    assert decision
    assert decision.reason is None


def test_an_allowed_decision_has_no_reason_to_report() -> None:
    with pytest.raises(PermanentError, match="no reason"):
        _ = _policy().check("https://jobs.example.com/").reason_name


def test_only_the_linkedin_source_run_may_reach_linkedin() -> None:
    """The flag lifts the automation ban; the host must still be declared."""
    declared = EgressPolicy(allowed_hosts={"www.linkedin.com"}, allow_linkedin=True)
    assert declared.check("https://www.linkedin.com/jobs")
    assert not EgressPolicy(allowed_hosts={"www.linkedin.com"}).check(
        "https://www.linkedin.com/jobs"
    )
    undeclared = _policy(allow_linkedin=True).check("https://www.linkedin.com/jobs")
    assert undeclared.reason is DenialReason.NOT_ALLOWED


def test_require_returns_an_allowed_url_and_raises_a_named_rule_otherwise() -> None:
    policy = _policy()
    assert policy.require("https://jobs.example.com/a") == "https://jobs.example.com/a"
    with pytest.raises(BlockedError) as caught:
        policy.require("http://10.0.0.5/")
    assert caught.value.rule == "egress_private"


def test_for_run_declares_the_target_extras_and_dev_origins_only() -> None:
    settings = BrowserSettings(allowed_local_ports=["5173", "8000"])
    policy = EgressPolicy.for_run(
        target_host="Jobs.Example.com",
        extra_hosts={"CDN.Example.com"},
        settings=settings,
    )
    assert {"jobs.example.com", "cdn.example.com", "localhost", "127.0.0.1"} <= policy.allowed_hosts
    assert policy.allowed_loopback_ports == frozenset({5173, 8000})
    assert not policy.check("http://localhost:5432/")
    assert policy.check("http://localhost:5173/")


def test_for_run_without_settings_allows_no_loopback_port() -> None:
    policy = EgressPolicy.for_run(target_host="jobs.example.com")
    assert policy.allowed_loopback_ports == frozenset()
    assert not policy.check("http://localhost:8000/")


def test_with_hosts_returns_a_copy_and_leaves_the_original_alone() -> None:
    base = _policy(allow_linkedin=True)
    wider = base.with_hosts("New.Example.com")
    assert wider.check("https://new.example.com/")
    assert not base.check("https://new.example.com/")
    assert wider.allowed_loopback_ports == base.allowed_loopback_ports
    assert wider.allow_linkedin is True


def test_decisions_are_truthy_only_when_allowed() -> None:
    assert EgressDecision(True, "https://x")
    assert not EgressDecision(False, "https://x", reason=DenialReason.SCHEME)


class _Route:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    async def continue_(self) -> None:
        self.calls.append(("continue", ()))

    async def abort(self, *args: Any) -> None:
        self.calls.append(("abort", args))


def _request(url: str, *, navigation: bool) -> Any:
    return SimpleNamespace(url=url, is_navigation_request=lambda: navigation)


async def test_the_handler_lets_an_allowed_request_through() -> None:
    seen: list[Any] = []
    handler: Any = make_route_handler(_policy(), on_decision=lambda *a: seen.append(a))
    route = _Route()
    await handler(route, _request("https://jobs.example.com/apply", navigation=True))
    assert route.calls == [("continue", ())]
    assert seen == []


async def test_the_handler_aborts_and_reports_a_refused_navigation() -> None:
    seen: list[tuple[Any, bool]] = []
    handler: Any = make_route_handler(_policy(), on_decision=lambda d, nav: seen.append((d, nav)))
    route = _Route()
    await handler(route, _request("https://elsewhere.example.org/", navigation=True))
    assert route.calls == [("abort", ("blockedbyclient",))]
    [(decision, navigation)] = seen
    assert decision.reason is DenialReason.NOT_ALLOWED
    assert navigation is True


async def test_the_handler_aborts_a_refused_subresource_and_marks_it_so() -> None:
    seen: list[tuple[Any, bool]] = []
    handler: Any = make_route_handler(_policy(), on_decision=lambda d, nav: seen.append((d, nav)))
    route = _Route()
    await handler(route, _request("http://10.0.0.5/pixel.gif", navigation=False))
    assert route.calls == [("abort", ("blockedbyclient",))]
    assert seen[0][1] is False


async def test_the_handler_aborts_without_a_listener() -> None:
    handler: Any = make_route_handler(_policy())
    route = _Route()
    await handler(route, SimpleNamespace(url="http://10.0.0.5/"))
    assert route.calls == [("abort", ("blockedbyclient",))]
