"""The BambooHR boards adapter, against a mocked API.

No network: `httpx.MockTransport` serves the public
careers API shapes, and the clock and sleeper are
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
from app.infrastructure.sources.bamboohr import BambooHRSource

pytestmark = pytest.mark.unit

TENANT = "acme"
ORIGIN = f"https://{TENANT}.bamboohr.com"

_LISTING = {
    "meta": {"total": 3},
    "result": [
        {
            "id": "123456",
            "jobOpeningName": "Senior Engineer",
            "location": {"city": "Berlin", "state": "Berlin"},
            "isRemote": True,
        },
        {
            "id": "789012",
            "jobOpeningName": "Product Designer",
            "location": {"city": "London", "state": "England"},
            "isRemote": None,
        },
        {
            "id": "345678",
            "jobOpeningName": "Data Engineer",
            "location": {"city": "Cairo", "state": "Cairo"},
            "isRemote": False,
        },
    ],
}

_DETAILED = {
    "result": {
        "jobOpening": {
            "id": "123456",
            "jobOpeningName": "Senior Engineer",
            "description": "<p>Build the platform. Requires Python.</p>",
            "datePosted": "2026-01-15T10:30:00Z",
            "location": "Berlin",
            "employmentStatusLabel": "Full-time",
        },
    },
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
    tenant: str = TENANT,
    sleeper: _Sleeper | None = None,
    jitter: Callable[[], float] | None = None,
) -> BambooHRSource:
    return BambooHRSource(
        tenant,
        company="Acme",
        client=httpx.AsyncClient(transport=handler),
        rate_limit_per_host_rps=1000,
        monotonic=_FakeClock(),
        sleeper=sleeper or _Sleeper(),
        **({"jitter": jitter} if jitter is not None else {}),
    )


async def test_search_maps_the_board_listing() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_LISTING)

    source = _source(httpx.MockTransport(handler))
    jobs = await source.search(JobQuery(keywords=("engineer",)))
    assert len(jobs) == 3
    assert jobs[0].source == "bamboohr"
    assert jobs[0].external_id == "123456"
    assert jobs[0].title == "Senior Engineer"
    assert jobs[0].url == f"{ORIGIN}/careers/123456"
    assert jobs[0].company_raw == "Acme"
    assert jobs[0].location_raw == "Berlin, Berlin, Remote"
    assert jobs[0].remote is True
    # The list endpoint carries no description and no
    # publish date; an absent date is unknown, not
    # invented.
    assert jobs[0].description_html == ""
    assert jobs[0].posted_at is None
    assert jobs[0].raw["id"] == "123456"
    assert jobs[1].location_raw == "London, England"
    assert jobs[1].remote is None
    assert jobs[2].remote is False


async def test_search_requests_the_tenant_list() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=_LISTING)

    source = _source(httpx.MockTransport(handler))
    await source.search(JobQuery(keywords=("x",)))
    assert seen[0] == f"{ORIGIN}/careers/list"


async def test_a_row_without_an_id_is_dropped() -> None:
    """The URL is the dedup key, so a row without an
    id would collapse distinct postings together."""
    listing = {
        "result": [
            {"jobOpeningName": "No Id"},
            {"id": "123456", "jobOpeningName": "Senior Engineer"},
        ],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=listing)

    source = _source(httpx.MockTransport(handler))
    jobs = await source.search(JobQuery(keywords=("x",)))
    assert [job.external_id for job in jobs] == ["123456"]


async def test_get_job_fetches_the_full_posting() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_DETAILED)

    source = _source(httpx.MockTransport(handler))
    job = await source.get_job(f"{ORIGIN}/careers/123456")
    assert job.external_id == "123456"
    assert job.title == "Senior Engineer"
    assert "Requires Python" in job.description_html
    assert job.location_raw == "Berlin"
    assert job.employment_type == "Full-time"
    assert job.posted_at == datetime(2026, 1, 15, 10, 30, tzinfo=UTC)


async def test_get_job_rejects_a_malformed_detail() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"result": {}})

    source = _source(httpx.MockTransport(handler))
    with pytest.raises(PermanentError):
        await source.get_job(f"{ORIGIN}/careers/123456")


async def test_an_invalid_tenant_is_rejected() -> None:
    """The tenant becomes a hostname, so a value that
    is not a single DNS label is refused at
    construction, before any request is built."""
    with pytest.raises(PermanentError):
        BambooHRSource("evil.example.com/x")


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
        httpx.MockTransport(
            lambda request: httpx.Response(200, json={"result": "oops"})
        )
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
    assert len(jobs) == 3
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
        httpx.MockTransport(lambda request: httpx.Response(200, json=_LISTING))
    )
    assert await source.supports_application() is True


async def test_an_empty_tenant_is_unconfigured() -> None:
    source = _source(
        httpx.MockTransport(lambda request: httpx.Response(200, json=_LISTING)),
        tenant="",
    )
    assert await source.is_configured() is False
    assert source.requires_credentials is False
