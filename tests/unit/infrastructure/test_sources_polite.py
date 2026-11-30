"""The polite HTTP layer: robots.txt rules, honest agent, pacing and error classes."""

from __future__ import annotations

import httpx
import pytest

from app.domain.common.errors import BlockedError, PermanentError, TransientError
from app.infrastructure.sources.polite import (
    USER_AGENT,
    PoliteClient,
    RobotsRules,
    json_object,
)

pytestmark = pytest.mark.unit

ROBOTS = """
User-agent: *
Disallow: /private/
Disallow: /*?page=
Disallow: /search$
Allow: /private/open/

User-agent: shortlisted
Disallow: /named-only/
"""


def test_the_group_naming_this_product_wins_over_the_wildcard() -> None:
    rules = RobotsRules.parse(ROBOTS)
    assert rules.allows("/private/thing") is True  # the wildcard group is not ours
    assert rules.allows("/named-only/x") is False


def test_wildcard_rules_longest_match_and_end_anchor() -> None:
    star = RobotsRules.parse(ROBOTS.split("User-agent: shortlisted")[0])
    assert star.allows("/private/thing") is False
    assert star.allows("/private/open/thing") is True  # the longer Allow wins
    assert star.allows("/jobs?page=2") is False
    assert star.allows("/jobs?q=ml") is True
    assert star.allows("/search") is False
    assert star.allows("/search/more") is True  # `$` anchors the end


def test_an_empty_disallow_and_comments_allow_everything() -> None:
    rules = RobotsRules.parse("# hi\nUser-agent: *\nDisallow:  # nothing\n")
    assert rules.allows("/anything") is True


def test_allow_wins_a_tie() -> None:
    rules = RobotsRules.parse("User-agent: *\nDisallow: /a\nAllow: /a\n")
    assert rules.allows("/a") is True


def _client(handler: httpx.MockTransport, **kw: object) -> PoliteClient:
    async def no_sleep(_: float) -> None:
        return None

    return PoliteClient(
        label="Probe",
        client=httpx.AsyncClient(transport=handler),
        rate_limit_per_host_rps=0,
        sleeper=no_sleep,
        jitter=lambda: 0.0,
        **kw,  # type: ignore[arg-type]
    )


async def test_requests_carry_the_honest_agent_and_robots_is_read_once() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /nope\n")
        return httpx.Response(200, json={"ok": True})

    client = _client(httpx.MockTransport(handler))
    await client.get("https://site.test/a")
    await client.get("https://site.test/b")
    assert [r.url.path for r in seen].count("/robots.txt") == 1
    assert {r.headers["user-agent"] for r in seen} == {USER_AGENT}
    assert "shortlisted" in USER_AGENT.lower()


async def test_a_path_robots_forbids_is_never_requested() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(200, text="User-agent: *\nDisallow: /nope\n")

    client = _client(httpx.MockTransport(handler))
    with pytest.raises(BlockedError) as caught:
        await client.get("https://site.test/nope/x")
    assert caught.value.rule == "robots_txt"
    assert seen == ["/robots.txt"]


@pytest.mark.parametrize("status", [404, 500])
async def test_an_unreadable_robots_file_allows_the_request(status: int) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(status)
        return httpx.Response(200, json={})

    response = await _client(httpx.MockTransport(handler)).get("https://site.test/a")
    assert response.status_code == 200


async def test_a_robots_transport_failure_allows_the_request() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            raise httpx.ConnectError("down")
        return httpx.Response(200, json={})

    assert (await _client(httpx.MockTransport(handler)).get("https://site.test/a")).is_success


async def test_robots_can_be_switched_off_for_a_documented_api() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(200, json={})

    await _client(httpx.MockTransport(handler), respect_robots=False).get("https://site.test/a")
    assert seen == ["/a"]


@pytest.mark.parametrize(
    ("status", "error"), [(403, PermanentError), (404, PermanentError), (503, TransientError)]
)
async def test_statuses_are_classified_like_every_other_source(
    status: int, error: type[Exception]
) -> None:
    client = _client(httpx.MockTransport(lambda r: httpx.Response(status)), respect_robots=False)
    with pytest.raises(error):
        await client.get("https://site.test/a")


async def test_a_throttle_is_retried_then_gives_up_as_transient() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, headers={"Retry-After": "1"})

    client = _client(httpx.MockTransport(handler), respect_robots=False)
    with pytest.raises(TransientError, match="rate limit"):
        await client.get("https://site.test/a")
    assert calls == 3


async def test_a_throttle_that_clears_returns_the_answer() -> None:
    answers = iter([429, 200])
    client = _client(
        httpx.MockTransport(lambda r: httpx.Response(next(answers), json={"a": 1})),
        respect_robots=False,
    )
    assert (await client.get("https://site.test/a")).json() == {"a": 1}


async def test_a_dropped_connection_is_transient() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("reset")

    with pytest.raises(TransientError):
        await _client(httpx.MockTransport(handler), respect_robots=False).get("https://site.test/")


async def test_post_json_sends_the_chosen_content_type_and_body() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    client = _client(httpx.MockTransport(handler), respect_robots=False)
    await client.post_json(
        "https://site.test/q", {"query": "ml"}, content_type="application/x+json"
    )
    assert seen[0].headers["content-type"] == "application/x+json"
    assert seen[0].content == b'{"query": "ml"}'


async def test_close_only_closes_a_client_it_built() -> None:
    client = PoliteClient(label="Probe")
    await client.close()  # nothing built yet: a no-op
    await _client(httpx.MockTransport(lambda r: httpx.Response(200))).close()


def test_json_object_names_the_source_when_the_body_is_not_an_object() -> None:
    request = httpx.Request("GET", "https://site.test/x")
    with pytest.raises(PermanentError, match="not JSON"):
        json_object(httpx.Response(200, text="<html>", request=request), label="Probe")
    with pytest.raises(PermanentError, match="not an object"):
        json_object(httpx.Response(200, json=[1], request=request), label="Probe")
