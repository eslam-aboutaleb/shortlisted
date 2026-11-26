"""The Teamtailor boards adapter, against a mocked feed.

No network: `httpx.MockTransport` serves the public
RSS feed shapes, and the clock and sleeper are
injected so rate limiting and 429 backoff are
observable without waiting real time.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import pytest

from app.domain.common.errors import PermanentError, TransientError
from app.domain.ports import JobQuery
from app.infrastructure.sources.teamtailor import TeamtailorSource

pytestmark = pytest.mark.unit

BOARD_SLUG = "acme"

_FEED = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:tt="https://teamtailor.com/schema">
  <channel>
    <title>Acme jobs</title>
    <item>
      <title>Senior Engineer</title>
      <link>https://{BOARD_SLUG}.teamtailor.com/jobs/abc-123</link>
      <description>&lt;p&gt;Build the platform. Requires Python.&lt;/p&gt;</description>
      <pubDate>Wed, 15 Jan 2025 10:30:00 +0000</pubDate>
      <remoteStatus>fully</remoteStatus>
      <tt:city>Berlin</tt:city>
      <tt:country>Germany</tt:country>
    </item>
    <item>
      <title>Product Designer</title>
      <link>https://{BOARD_SLUG}.teamtailor.com/jobs/def-456</link>
      <description>Design the product.</description>
      <pubDate>Mon, 01 Jan 2025 08:00:00 +0000</pubDate>
      <remoteStatus>none</remoteStatus>
      <tt:city>London</tt:city>
      <tt:country>United Kingdom</tt:country>
    </item>
  </channel>
</rss>
"""


class _FakeClock:
    """A clock that jumps forward, so pacing never delays."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        self.now += 100.0
        return self.now


class _Sleeper:
    """Records delays instead of sleeping."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


def _source(
    handler: httpx.MockTransport,
    *,
    board_slug: str = BOARD_SLUG,
    sleeper: _Sleeper | None = None,
    jitter: Callable[[], float] | None = None,
) -> TeamtailorSource:
    return TeamtailorSource(
        board_slug,
        company="Acme",
        client=httpx.AsyncClient(transport=handler),
        rate_limit_per_host_rps=1000,
        monotonic=_FakeClock(),
        sleeper=sleeper or _Sleeper(),
        **({"jitter": jitter} if jitter is not None else {}),
    )


async def test_search_maps_the_feed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=_FEED)

    source = _source(httpx.MockTransport(handler))
    jobs = await source.search(JobQuery(keywords=("engineer",)))
    assert len(jobs) == 2
    assert jobs[0].source == "teamtailor"
    assert jobs[0].external_id == "abc-123"
    assert jobs[0].title == "Senior Engineer"
    assert jobs[0].url == f"https://{BOARD_SLUG}.teamtailor.com/jobs/abc-123"
    assert "Requires Python" in jobs[0].description_html
    assert jobs[0].company_raw == "Acme"
    assert jobs[0].location_raw == "Berlin, Germany"
    assert jobs[0].remote is True
    assert jobs[0].posted_at == datetime(2025, 1, 15, 10, 30, tzinfo=UTC)
    assert jobs[0].raw["title"] == "Senior Engineer"
    assert jobs[1].location_raw == "London, United Kingdom"
    assert jobs[1].remote is None


async def test_search_requests_the_boards_feed() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, text=_FEED)

    source = _source(httpx.MockTransport(handler))
    await source.search(JobQuery(keywords=("x",)))
    assert seen[0] == f"https://{BOARD_SLUG}.teamtailor.com/jobs.rss"


async def test_html_entities_in_the_feed_are_decoded() -> None:
    """Teamtailor feeds carry HTML entities XML does
    not predefine; a feed with one must still parse,
    and the decoded text must come out."""
    feed = f"""<rss version="2.0">
      <channel>
        <item>
          <title>Senior&nbsp;Engineer</title>
          <link>https://{BOARD_SLUG}.teamtailor.com/jobs/abc-123</link>
          <description>Build&nbsp;the platform.</description>
        </item>
      </channel>
    </rss>"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=feed)

    source = _source(httpx.MockTransport(handler))
    jobs = await source.search(JobQuery(keywords=("x",)))
    assert jobs[0].title == "Senior Engineer"
    assert jobs[0].description_html == "Build the platform."


async def test_a_remote_posting_without_a_place_is_remote() -> None:
    feed = f"""<rss version="2.0">
      <channel>
        <item>
          <title>Remote Engineer</title>
          <link>https://{BOARD_SLUG}.teamtailor.com/jobs/abc-123</link>
          <remoteStatus>temporary</remoteStatus>
        </item>
      </channel>
    </rss>"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=feed)

    source = _source(httpx.MockTransport(handler))
    jobs = await source.search(JobQuery(keywords=("x",)))
    assert jobs[0].location_raw == "Remote"
    assert jobs[0].remote is True


async def test_an_entry_without_a_link_is_dropped() -> None:
    feed = f"""<rss version="2.0">
      <channel>
        <item>
          <title>No Link</title>
        </item>
        <item>
          <title>With Link</title>
          <link>https://{BOARD_SLUG}.teamtailor.com/jobs/abc-123</link>
        </item>
      </channel>
    </rss>"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=feed)

    source = _source(httpx.MockTransport(handler))
    jobs = await source.search(JobQuery(keywords=("x",)))
    assert [job.title for job in jobs] == ["With Link"]


async def test_a_branded_job_link_is_kept() -> None:
    """Job links frequently live on a branded custom
    domain, so only the scheme is pinned, never the
    host."""
    feed = """<rss version="2.0">
      <channel>
        <item>
          <title>Senior Engineer</title>
          <link>https://careers.acme.com/jobs/abc-123</link>
        </item>
      </channel>
    </rss>"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=feed)

    source = _source(httpx.MockTransport(handler))
    jobs = await source.search(JobQuery(keywords=("x",)))
    assert jobs[0].url == "https://careers.acme.com/jobs/abc-123"


async def test_get_job_fetches_the_full_posting() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=_FEED)

    source = _source(httpx.MockTransport(handler))
    job = await source.get_job(f"https://{BOARD_SLUG}.teamtailor.com/jobs/abc-123")
    assert job.external_id == "abc-123"
    assert job.title == "Senior Engineer"
    assert "Requires Python" in job.description_html


async def test_get_job_rejects_an_unknown_url() -> None:
    source = _source(
        httpx.MockTransport(lambda request: httpx.Response(200, text=_FEED))
    )
    with pytest.raises(PermanentError):
        await source.get_job(f"https://{BOARD_SLUG}.teamtailor.com/jobs/nope")


async def test_an_invalid_board_slug_is_rejected() -> None:
    """The slug becomes a hostname, so a value that
    is not a single DNS label is refused at
    construction, before any request is built."""
    with pytest.raises(PermanentError):
        TeamtailorSource("evil.example.com/x")


async def test_a_server_error_is_transient() -> None:
    source = _source(httpx.MockTransport(lambda request: httpx.Response(503)))
    with pytest.raises(TransientError):
        await source.search(JobQuery(keywords=("x",)))


async def test_a_client_error_is_permanent() -> None:
    source = _source(httpx.MockTransport(lambda request: httpx.Response(404)))
    with pytest.raises(PermanentError):
        await source.search(JobQuery(keywords=("x",)))


async def test_a_malformed_feed_is_permanent() -> None:
    """A feed that does not parse is a broken board,
    which is loud rather than an empty list that
    would read as "no open roles"."""
    source = _source(
        httpx.MockTransport(lambda request: httpx.Response(200, text="not xml"))
    )
    with pytest.raises(PermanentError):
        await source.search(JobQuery(keywords=("x",)))


async def test_a_network_error_is_transient() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    source = _source(httpx.MockTransport(handler))
    with pytest.raises(TransientError):
        await source.search(JobQuery(keywords=("x",)))


async def test_a_rate_limit_backs_off_and_retries() -> None:
    sleeper = _Sleeper()
    responses = [
        httpx.Response(429, headers={"Retry-After": "2"}),
        httpx.Response(200, text=_FEED),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return responses.pop(0)

    source = _source(httpx.MockTransport(handler), sleeper=sleeper)
    jobs = await source.search(JobQuery(keywords=("x",)))
    assert len(jobs) == 2
    assert sleeper.delays == [2.0]


async def test_a_rate_limit_that_never_clears_is_transient_and_bounded() -> None:
    sleeper = _Sleeper()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429)

    source = _source(httpx.MockTransport(handler), sleeper=sleeper, jitter=lambda: 0.5)

    with pytest.raises(TransientError) as raised:
        await source.search(JobQuery(keywords=("x",)))

    assert not isinstance(raised.value, PermanentError)
    assert calls == 3
    assert sleeper.delays == [2.0, 4.0]


async def test_supports_application_is_true() -> None:
    source = _source(
        httpx.MockTransport(lambda request: httpx.Response(200, text=_FEED))
    )
    assert await source.supports_application() is True


async def test_an_empty_board_slug_is_unconfigured() -> None:
    source = _source(
        httpx.MockTransport(lambda request: httpx.Response(200, text=_FEED)),
        board_slug="",
    )
    assert await source.is_configured() is False
    assert source.requires_credentials is False
