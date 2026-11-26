"""The Remotive board-wide source, against a mocked API.

No network: `httpx.MockTransport` serves the public
remote-jobs feed shape, and the clock and sleeper are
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
from app.infrastructure.sources.remotive import RemotiveSource

pytestmark = pytest.mark.unit

_LISTING = {
    "jobs": [
        {
            "id": 12345,
            "url": "https://remotive.com/api/remote-jobs/12345",
            "title": "Senior Engineer",
            "description": "Build the platform. Requires Python.",
            "company_name": "Acme",
            "candidate_required_location": "Worldwide",
            "salary": "$120k - $150k / year",
            "publication_date": "2026-01-15T10:30:00Z",
            "tags": ["python", "backend"],
        },
        {
            "id": 67890,
            "url": "https://remotive.com/api/remote-jobs/67890",
            "title": "Product Designer",
            "description": "Design the product.",
            "company_name": "Beta",
            "candidate_required_location": "EU",
            "salary": "",
            "publication_date": "2026-02-01T08:00:00Z",
            "tags": [],
        },
    ],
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
) -> RemotiveSource:
    return RemotiveSource(
        client=httpx.AsyncClient(transport=handler),
        rate_limit_per_host_rps=1000,
        monotonic=_FakeClock(),
        sleeper=sleeper or _Sleeper(),
        **({"jitter": jitter} if jitter is not None else {}),
    )


async def test_search_maps_the_feed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_LISTING)

    source = _source(httpx.MockTransport(handler))
    jobs = await source.search(JobQuery(keywords=("engineer",)))
    assert len(jobs) == 2
    assert jobs[0].source == "remotive"
    assert jobs[0].external_id == "12345"
    assert jobs[0].title == "Senior Engineer"
    assert jobs[0].url == "https://remotive.com/api/remote-jobs/12345"
    assert "Requires Python" in jobs[0].description_html
    assert jobs[0].company_raw == "Acme"
    assert jobs[0].location_raw == "Worldwide"
    assert jobs[0].posted_at == datetime(2026, 1, 15, 10, 30, tzinfo=UTC)
    assert jobs[0].tags == ("python", "backend")
    assert jobs[0].raw["id"] == 12345
    assert jobs[1].location_raw == "EU"
    assert jobs[1].tags == ()


async def test_every_posting_is_remote() -> None:
    """The feed is the remote-jobs board: remote is
    the feed's definition, not a per-posting guess."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_LISTING)

    source = _source(httpx.MockTransport(handler))
    jobs = await source.search(JobQuery(keywords=("x",)))
    assert all(job.remote is True for job in jobs)


async def test_a_salary_without_a_currency_code_carries_no_currency() -> None:
    """The feed states a display string with a bare `$`
    and no currency code; the currency is left for the
    application layer's parser to read from the text,
    never invented here."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_LISTING)

    source = _source(httpx.MockTransport(handler))
    jobs = await source.search(JobQuery(keywords=("x",)))
    assert jobs[0].salary_raw == "$120k - $150k / year"
    assert jobs[0].currency_raw is None
    assert jobs[1].salary_raw is None


async def test_search_requests_the_remote_jobs_feed() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=_LISTING)

    source = _source(httpx.MockTransport(handler))
    await source.search(JobQuery(keywords=("x",)))
    assert seen[0] == "https://remotive.com/api/remote-jobs"


async def test_a_custom_base_url_is_honoured() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=_LISTING)

    source = RemotiveSource(
        base_url="https://mirror.example.com/api/",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    await source.search(JobQuery(keywords=("x",)))
    assert seen[0] == "https://mirror.example.com/api/remote-jobs"


async def test_a_job_without_a_title_or_url_is_dropped() -> None:
    listing = {
        "jobs": [
            {"id": 1, "title": "No URL"},
            {"id": 2, "url": "https://remotive.com/api/remote-jobs/2"},
            {
                "id": 3,
                "title": "With URL",
                "url": "https://remotive.com/api/remote-jobs/3",
            },
        ],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=listing)

    source = _source(httpx.MockTransport(handler))
    jobs = await source.search(JobQuery(keywords=("x",)))
    assert [job.external_id for job in jobs] == ["3"]


async def test_get_job_fetches_the_full_posting() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_LISTING)

    source = _source(httpx.MockTransport(handler))
    job = await source.get_job("https://remotive.com/api/remote-jobs/12345")
    assert job.external_id == "12345"
    assert job.title == "Senior Engineer"
    assert "Requires Python" in job.description_html


async def test_get_job_rejects_an_unknown_url() -> None:
    source = _source(
        httpx.MockTransport(lambda request: httpx.Response(200, json=_LISTING))
    )
    with pytest.raises(PermanentError):
        await source.get_job("https://remotive.com/api/remote-jobs/nope")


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
    """Remotive is an aggregator: postings apply on the
    employer's own page, whose flow this adapter does
    not drive."""
    source = _source(
        httpx.MockTransport(lambda request: httpx.Response(200, json=_LISTING))
    )
    assert await source.supports_application() is False


async def test_the_source_is_always_configured() -> None:
    """The feed is board-wide: it needs no tenant and
    no key, so there is no unconfigured state."""
    source = _source(
        httpx.MockTransport(lambda request: httpx.Response(200, json=_LISTING))
    )
    assert await source.is_configured() is True
    assert source.requires_credentials is False
