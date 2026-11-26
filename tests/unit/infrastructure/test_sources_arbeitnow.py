"""The Arbeitnow board-wide source, against a mocked API.

No network: `httpx.MockTransport` serves the public
job-board API shapes, and the clock and sleeper are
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
from app.infrastructure.sources.arbeitnow import (
    DEFAULT_MAX_PAGES,
    PER_PAGE,
    ArbeitnowSource,
)

pytestmark = pytest.mark.unit

#: `created_at` is epoch seconds.
_CREATED_AT = 1736931000


def _posting(slug: str, *, title: str = "Senior Engineer") -> dict[str, object]:
    return {
        "slug": slug,
        "company_name": "Acme",
        "title": title,
        "description": "Build the platform. Requires Python.",
        "remote": True,
        "url": f"https://www.arbeitnow.com/job/{slug}",
        "tags": ["python", "backend"],
        "job_types": ["full_time"],
        "location": "Berlin",
        "created_at": _CREATED_AT,
    }


_LISTING = {
    "data": [
        _posting("senior-engineer"),
        {
            **_posting("product-designer", title="Product Designer"),
            "description": "Design the product.",
            "remote": False,
            "location": "London",
            "tags": [],
            "job_types": [],
        },
    ],
    "links": {},
    "meta": {"total": 2},
}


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
    sleeper: _Sleeper | None = None,
    jitter: Callable[[], float] | None = None,
    max_pages: int = DEFAULT_MAX_PAGES,
) -> ArbeitnowSource:
    return ArbeitnowSource(
        client=httpx.AsyncClient(transport=handler),
        max_pages=max_pages,
        rate_limit_per_host_rps=1000,
        monotonic=_FakeClock(),
        sleeper=sleeper or _Sleeper(),
        **({"jitter": jitter} if jitter is not None else {}),
    )


async def test_search_maps_the_first_page() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_LISTING)

    source = _source(httpx.MockTransport(handler))
    jobs = await source.search(JobQuery(keywords=("engineer",)))
    assert len(jobs) == 2
    assert jobs[0].source == "arbeitnow"
    assert jobs[0].external_id == "senior-engineer"
    assert jobs[0].title == "Senior Engineer"
    assert jobs[0].url == "https://www.arbeitnow.com/job/senior-engineer"
    assert "Requires Python" in jobs[0].description_html
    assert jobs[0].company_raw == "Acme"
    assert jobs[0].location_raw == "Berlin, Remote"
    assert jobs[0].remote is True
    assert jobs[0].employment_type == "full_time"
    assert jobs[0].tags == ("python", "backend")
    assert jobs[0].posted_at == datetime.fromtimestamp(_CREATED_AT, tz=UTC)
    assert jobs[0].raw["slug"] == "senior-engineer"
    assert jobs[1].location_raw == "London"
    assert jobs[1].remote is False
    assert jobs[1].employment_type is None
    assert jobs[1].tags == ()


async def test_search_requests_the_first_page() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=_LISTING)

    source = _source(httpx.MockTransport(handler))
    await source.search(JobQuery(keywords=("x",)))
    assert seen[0] == "https://www.arbeitnow.com/api/job-board-api?page=1"


async def test_search_stops_at_a_short_page() -> None:
    """A short page is the feed's own
    end-of-results signal, so no further page is
    requested."""
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=_LISTING)

    source = _source(httpx.MockTransport(handler))
    jobs = await source.search(JobQuery(keywords=("x",), limit=100))
    assert len(jobs) == 2
    assert calls == 1


async def test_search_walks_pages_until_the_limit() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        page = calls
        data = [_posting(f"job-{page}-{index}") for index in range(PER_PAGE)]
        return httpx.Response(200, json={"data": data})

    source = _source(httpx.MockTransport(handler))
    jobs = await source.search(JobQuery(keywords=("x",), limit=PER_PAGE + 1))
    assert len(jobs) == PER_PAGE + 1
    assert calls == 2


async def test_the_page_cap_bounds_the_walk() -> None:
    """The page cap is a ceiling no payload can
    argue with: full pages never end the walk on
    their own."""
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        data = [_posting(f"job-{calls}-{index}") for index in range(PER_PAGE)]
        return httpx.Response(200, json={"data": data})

    source = _source(
        httpx.MockTransport(handler),
        max_pages=2,
    )
    jobs = await source.search(JobQuery(keywords=("x",), limit=10_000))
    assert calls == 2
    assert len(jobs) == 2 * PER_PAGE


async def test_an_off_host_url_is_dropped() -> None:
    """Arbeitnow always serves postings on its own
    host, so an off-host URL is untrusted and the
    entry is dropped rather than emitted with a
    link this board did not vouch for."""
    listing = {
        "data": [
            {**_posting("senior-engineer"), "url": "https://evil.example.com/x"},
            _posting("product-designer"),
        ],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=listing)

    source = _source(httpx.MockTransport(handler))
    jobs = await source.search(JobQuery(keywords=("x",)))
    assert [job.external_id for job in jobs] == ["product-designer"]


async def test_a_job_without_a_title_is_dropped() -> None:
    listing = {"data": [{**_posting("senior-engineer"), "title": ""}]}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=listing)

    source = _source(httpx.MockTransport(handler))
    jobs = await source.search(JobQuery(keywords=("x",)))
    assert jobs == []


async def test_get_job_fetches_the_full_posting() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_LISTING)

    source = _source(httpx.MockTransport(handler))
    job = await source.get_job("https://www.arbeitnow.com/job/senior-engineer")
    assert job.external_id == "senior-engineer"
    assert job.title == "Senior Engineer"
    assert "Requires Python" in job.description_html


async def test_get_job_rejects_an_unknown_url() -> None:
    source = _source(
        httpx.MockTransport(lambda request: httpx.Response(200, json=_LISTING))
    )
    with pytest.raises(PermanentError):
        await source.get_job("https://www.arbeitnow.com/job/nope")


async def test_a_server_error_is_transient() -> None:
    source = _source(httpx.MockTransport(lambda request: httpx.Response(503)))
    with pytest.raises(TransientError):
        await source.search(JobQuery(keywords=("x",)))


async def test_a_client_error_is_permanent() -> None:
    source = _source(httpx.MockTransport(lambda request: httpx.Response(404)))
    with pytest.raises(PermanentError):
        await source.search(JobQuery(keywords=("x",)))


async def test_a_malformed_payload_is_permanent() -> None:
    source = _source(
        httpx.MockTransport(lambda request: httpx.Response(200, json={"data": "oops"}))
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
        httpx.Response(200, json=_LISTING),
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


async def test_supports_application_is_false() -> None:
    """Arbeitnow is an aggregator: postings apply on
    the employer's own page, whose flow this
    adapter does not drive."""
    source = _source(
        httpx.MockTransport(lambda request: httpx.Response(200, json=_LISTING))
    )
    assert await source.supports_application() is False


async def test_the_source_is_always_configured() -> None:
    """The feed is board-wide: it needs no tenant
    and no key, so there is no unconfigured
    state."""
    source = _source(
        httpx.MockTransport(lambda request: httpx.Response(200, json=_LISTING))
    )
    assert await source.is_configured() is True
    assert source.requires_credentials is False
