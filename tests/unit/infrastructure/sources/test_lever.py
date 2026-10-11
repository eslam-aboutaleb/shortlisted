"""The Lever postings adapter, against a mocked API.

No network: `httpx.MockTransport` serves the public
postings API shapes, and the clock and sleeper are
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
from app.infrastructure.sources.lever import LeverSource

pytestmark = pytest.mark.unit

COMPANY = "acme"

#: A posting, as the postings endpoint answers one.
_POSTING = {
    "id": "abc-123",
    "text": "Senior Engineer",
    "hostedUrl": f"https://jobs.lever.co/{COMPANY}/abc-123",
    "descriptionHtml": "<p>Build the platform. Requires Python.</p>",
    "categories": {
        "location": "Remote",
        "team": "Engineering",
        "commitment": "Full-time",
    },
    "postedAt": "2026-01-15T10:30:00Z",
}

_LISTING = [
    _POSTING,
    {
        "id": "def-456",
        "text": "Product Designer",
        "hostedUrl": f"https://jobs.lever.co/{COMPANY}/def-456",
        "descriptionHtml": "<p>Design the product.</p>",
        "categories": {"location": "Berlin"},
        "postedAt": "2026-02-01T08:00:00Z",
    },
]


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


def _board_handler(
    postings: list[dict],
) -> Callable[[httpx.Request], httpx.Response]:
    """Serve the postings endpoint: the whole board, or one posting.

    `GET /v0/postings/{company}` answers the array;
    `GET /v0/postings/{company}/{posting_id}` answers
    the one posting with that id.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        segments = [segment for segment in request.url.path.split("/") if segment]
        if len(segments) == 3:  # v0/postings/{company}
            return httpx.Response(200, json=postings)
        posting_id = segments[-1]
        for posting in postings:
            if posting.get("id") == posting_id:
                return httpx.Response(200, json=posting)
        return httpx.Response(404, json={})

    return handler


def _source(
    handler: httpx.MockTransport,
    *,
    company: str = COMPANY,
    sleeper: _Sleeper | None = None,
    jitter: Callable[[], float] | None = None,
) -> LeverSource:
    return LeverSource(
        company,
        client=httpx.AsyncClient(transport=handler),
        rate_limit_per_host_rps=1000,
        clock=_FakeClock(),
        sleeper=sleeper or _Sleeper(),
        **({"jitter": jitter} if jitter is not None else {}),
    )


async def test_search_maps_the_board_listing() -> None:
    source = _source(httpx.MockTransport(_board_handler(_LISTING)))
    jobs = await source.search(JobQuery(keywords=("engineer",)))
    assert len(jobs) == 2
    assert jobs[0].source == "lever"
    assert jobs[0].external_id == "abc-123"
    assert jobs[0].title == "Senior Engineer"
    assert jobs[0].url == f"https://jobs.lever.co/{COMPANY}/abc-123"
    assert "Requires Python" in jobs[0].description_html
    assert jobs[0].company_raw == COMPANY
    assert jobs[0].location_raw == "Remote"
    assert jobs[0].remote is True
    assert jobs[0].tags == ("Engineering", "Full-time")
    assert jobs[0].posted_at == datetime(2026, 1, 15, 10, 30, tzinfo=UTC)
    assert jobs[0].raw["id"] == "abc-123"
    assert jobs[1].location_raw == "Berlin"
    assert jobs[1].remote is False


async def test_search_requests_the_company_handle() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=_LISTING)

    source = _source(httpx.MockTransport(handler))
    await source.search(JobQuery(keywords=("x",)))
    assert f"/v0/postings/{COMPANY}" in seen[0]
    assert "mode=json" in seen[0]


async def test_an_empty_board_is_an_empty_list() -> None:
    """A board with no openings is `[]`, a normal outcome."""
    source = _source(httpx.MockTransport(_board_handler([])))
    assert await source.search(JobQuery(keywords=("x",))) == []


async def test_get_job_fetches_the_single_posting() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return _board_handler(_LISTING)(request)

    source = _source(httpx.MockTransport(handler))
    job = await source.get_job(f"https://jobs.lever.co/{COMPANY}/abc-123")
    assert job.external_id == "abc-123"
    assert job.title == "Senior Engineer"
    assert job.description_html == "<p>Build the platform. Requires Python.</p>"
    assert job.url == f"https://jobs.lever.co/{COMPANY}/abc-123"
    assert job.location_raw == "Remote"
    assert job.remote is True
    assert f"/v0/postings/{COMPANY}/abc-123" in seen[0]
    assert "mode=json" in seen[0]


async def test_get_job_resolves_a_custom_domain_url() -> None:
    """`hostedUrl` may live on the employer's own domain."""
    source = _source(httpx.MockTransport(_board_handler(_LISTING)))
    job = await source.get_job(f"https://{COMPANY}.lever.co/jobs/abc-123")
    assert job.external_id == "abc-123"
    assert job.url == f"https://{COMPANY}.lever.co/jobs/abc-123"


async def test_get_job_rejects_an_unknown_posting() -> None:
    source = _source(httpx.MockTransport(lambda request: httpx.Response(404, json={})))
    with pytest.raises(PermanentError):
        await source.get_job(f"https://jobs.lever.co/{COMPANY}/nope")


async def test_get_job_rejects_a_url_without_a_posting_id() -> None:
    source = _source(httpx.MockTransport(_board_handler(_LISTING)))
    with pytest.raises(PermanentError):
        await source.get_job(f"https://jobs.lever.co/{COMPANY}/")


async def test_get_job_rejects_a_url_with_no_path() -> None:
    source = _source(httpx.MockTransport(_board_handler(_LISTING)))
    with pytest.raises(PermanentError):
        await source.get_job("https://jobs.lever.co")


async def test_a_server_error_is_transient() -> None:
    source = _source(httpx.MockTransport(lambda request: httpx.Response(503)))
    with pytest.raises(TransientError):
        await source.search(JobQuery(keywords=("x",)))


async def test_a_client_error_is_permanent() -> None:
    source = _source(httpx.MockTransport(lambda request: httpx.Response(404)))
    with pytest.raises(PermanentError):
        await source.search(JobQuery(keywords=("x",)))


async def test_a_malformed_payload_is_permanent() -> None:
    """The endpoint answers an array; an object is a broken board."""
    source = _source(
        httpx.MockTransport(lambda request: httpx.Response(200, json={"postings": []}))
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

    The delay is a capped exponential with jitter, so a
    board that keeps throttling does not hold the worker
    in lockstep with every other caller.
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


async def test_undated_and_missing_fields_are_none() -> None:
    """A posting without a date, location or categories is
    mapped, not guessed at: the optional fields are `None`."""
    posting = {
        "id": "ghi-789",
        "text": "Intern",
        "hostedUrl": f"https://jobs.lever.co/{COMPANY}/ghi-789",
    }
    source = _source(httpx.MockTransport(_board_handler([posting])))
    (job,) = await source.search(JobQuery(keywords=("x",)))
    assert job.posted_at is None
    assert job.location_raw is None
    assert job.remote is None
    assert job.tags == ()


async def test_an_unparseable_date_is_none_not_a_guess() -> None:
    posting = {**_POSTING, "postedAt": "not-a-date"}
    source = _source(httpx.MockTransport(_board_handler([posting])))
    (job,) = await source.search(JobQuery(keywords=("x",)))
    assert job.posted_at is None


async def test_supports_application_is_true() -> None:
    source = _source(httpx.MockTransport(_board_handler(_LISTING)))
    assert await source.supports_application() is True


async def test_an_empty_company_handle_is_unconfigured() -> None:
    source = _source(httpx.MockTransport(_board_handler(_LISTING)), company="")
    assert await source.is_configured() is False
    assert source.requires_credentials is False
