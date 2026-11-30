"""The Greenhouse boards adapter, against a mocked API.

No network: `httpx.MockTransport` serves the public
boards API shapes, and the clock and sleeper are
injected so rate limiting and 429 backoff are
observable without waiting real time.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import pytest

from app.domain.common.errors import PermanentError, TransientError
from app.domain.ports import JobQuery
from app.infrastructure.sources.client import RateLimiter, backoff_seconds
from app.infrastructure.sources.greenhouse import GreenhouseSource

pytestmark = pytest.mark.unit

BOARD_TOKEN = "acme"

# The shape boards-api.greenhouse.io/v1/boards/<token>/jobs?content=true returns
# (checked against gitlab's live board on 2026-11-29): a "jobs" list whose
# "content" is an HTML-escaped description, with first_published and updated_at.
_LISTING = {
    "jobs": [
        {
            "id": 123456,
            "title": "Senior Engineer",
            "location": {"name": "Remote"},
            "first_published": "2026-01-15T10:30:00Z",
            "updated_at": "2026-01-20T10:30:00Z",
            "content": "&lt;p&gt;Build &amp;amp; run the platform in Python.&lt;/p&gt;",
            "absolute_url": (f"https://boards.greenhouse.io/{BOARD_TOKEN}/jobs/123456"),
            "tags": ["python", "backend"],
        },
        {
            "id": 789012,
            "title": "Product Designer",
            "location": {"name": "Berlin"},
            "created_at": "2026-02-01T08:00:00Z",
            "absolute_url": (f"https://boards.greenhouse.io/{BOARD_TOKEN}/jobs/789012"),
            "tags": [],
        },
    ],
    "meta": {"total": 2},
}

_DETAILED = {
    "id": 123456,
    "title": "Senior Engineer",
    "content": "<p>Build the platform. Requires Python and Kubernetes.</p>",
    "location": {"name": "Remote"},
    "created_at": "2026-01-15T10:30:00Z",
    "tags": ["python", "backend"],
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
    board_token: str = BOARD_TOKEN,
    sleeper: _Sleeper | None = None,
    jitter: Callable[[], float] | None = None,
) -> GreenhouseSource:
    return GreenhouseSource(
        board_token,
        company="Acme",
        client=httpx.AsyncClient(transport=handler),
        rate_limit_per_host_rps=1000,
        clock=_FakeClock(),
        sleeper=sleeper or _Sleeper(),
        **({"jitter": jitter} if jitter is not None else {}),
    )


async def test_search_maps_the_board_listing() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_LISTING)

    source = _source(httpx.MockTransport(handler))
    jobs = await source.search(JobQuery(keywords=("engineer",)))
    assert len(jobs) == 2
    assert jobs[0].source == "greenhouse"
    assert jobs[0].external_id == "123456"
    assert jobs[0].title == "Senior Engineer"
    assert jobs[0].location_raw == "Remote"
    assert jobs[0].remote is True
    assert jobs[0].company_raw == "Acme"
    assert jobs[0].posted_at == datetime(2026, 1, 15, 10, 30, tzinfo=UTC)
    assert jobs[0].tags == ("python", "backend")
    assert jobs[0].raw["id"] == 123456
    assert jobs[0].description_html == "<p>Build &amp; run the platform in Python.</p>"
    assert jobs[1].description_html == ""


async def test_search_asks_for_the_descriptions() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=_LISTING)

    source = _source(httpx.MockTransport(handler))
    await source.search(JobQuery(keywords=("x",)))
    assert seen[0].endswith("/v1/boards/acme/jobs?content=true")


async def test_get_job_fetches_the_full_posting() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_DETAILED)

    source = _source(httpx.MockTransport(handler))
    job = await source.get_job(f"https://boards.greenhouse.io/{BOARD_TOKEN}/jobs/123456")
    assert job.external_id == "123456"
    assert job.title == "Senior Engineer"
    assert "Requires Python and Kubernetes" in job.description_html
    assert job.remote is True


async def test_get_job_asks_the_board_the_url_names() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=_DETAILED)

    source = _source(httpx.MockTransport(handler))
    await source.get_job("https://job-boards.greenhouse.io/othercorp/jobs/777?gh_src=x")
    await source.get_job("https://careers.example.com/jobs/888")
    assert seen[0].endswith("/v1/boards/othercorp/jobs/777")
    assert seen[1].endswith(f"/v1/boards/{BOARD_TOKEN}/jobs/888")


async def test_get_job_rejects_a_non_greenhouse_url() -> None:
    source = _source(httpx.MockTransport(lambda request: httpx.Response(200, json={})))
    with pytest.raises(PermanentError):
        await source.get_job("https://example.com/jobs/abc")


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
        httpx.MockTransport(lambda request: httpx.Response(200, json={"jobs": "oops"}))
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


async def test_a_rate_limit_without_the_header_grows_with_capped_jitter() -> None:
    """Two throttled answers, then a normal one.

    The fixed 2s pause is gone: the delay is a capped exponential with
    jitter, so a board that keeps throttling does not hold the worker in
    lockstep with every other caller.
    """
    sleeper = _Sleeper()
    responses = [
        httpx.Response(429),
        httpx.Response(429),
        httpx.Response(200, json=_LISTING),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return responses.pop(0)

    source = _source(httpx.MockTransport(handler), sleeper=sleeper, jitter=lambda: 0.5)
    jobs = await source.search(JobQuery(keywords=("x",)))
    assert len(jobs) == 2
    assert sleeper.delays == [2.0, 4.0]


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


def test_the_shared_backoff_is_capped() -> None:
    assert [backoff_seconds(2.0, n, cap=30.0, rng=lambda: 0.5) for n in range(6)] == [
        2.0,
        4.0,
        8.0,
        16.0,
        30.0,
        30.0,
    ]


def test_the_shared_limiter_paces_one_host() -> None:
    """The limiter Greenhouse uses is shared, and it spaces a host out."""
    held: dict[str, float] = {"now": 100.0}
    sleeper = _Sleeper()
    limiter = RateLimiter(2.0, clock=lambda: held["now"], sleeper=sleeper)

    async def scenario() -> None:
        await limiter.acquire("boards-api.greenhouse.io")
        await limiter.acquire("boards-api.greenhouse.io")
        await limiter.acquire("boards-api.example")

    asyncio.run(scenario())

    assert sleeper.delays == [0.5]


async def test_supports_application_is_true() -> None:
    source = _source(httpx.MockTransport(lambda request: httpx.Response(200, json={})))
    assert await source.supports_application() is True


async def test_an_empty_board_token_is_unconfigured() -> None:
    source = _source(
        httpx.MockTransport(lambda request: httpx.Response(200, json={})),
        board_token="",
    )
    assert await source.is_configured() is False
    assert source.requires_credentials is False


# ---------------------------------------------------------------------------
# One kind, many boards
# ---------------------------------------------------------------------------


def test_the_identity_is_the_board_and_two_boards_are_two_identities() -> None:
    """`name` is the kind; `identity` is the board the adapter watches.

    The registry keys a registration on the pair, so this is what
    lets a deployment watch several boards: the kind never changes
    and the board tells the registrations apart.
    """
    acme = GreenhouseSource("acme")
    beta = GreenhouseSource("beta")

    assert acme.name == beta.name == "greenhouse"
    assert acme.identity == "acme"
    assert beta.identity == "beta"
    assert acme.identity != beta.identity


async def test_every_board_stamps_the_kind_on_its_postings() -> None:
    """`RawJob.source` is the kind for every board, never the identity.

    `source` is a domain field that dedup, persistence and the API
    read, so a board token must not leak into it: two boards post
    the same kind of job, and the board is wiring.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_LISTING)

    beta = _source(httpx.MockTransport(handler), board_token="beta")

    jobs = await beta.search(JobQuery(keywords=("engineer",)))

    assert beta.identity == "beta"
    assert [job.source for job in jobs] == ["greenhouse", "greenhouse"]
