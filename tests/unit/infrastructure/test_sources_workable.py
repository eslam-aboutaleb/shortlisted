"""The Workable boards adapter, against a mocked public API.

No network: `httpx.MockTransport` serves the two public JSON
shapes (the paged listing and the single posting), and the
clock and sleeper are injected so rate limiting and 429
backoff are observable without waiting real time. The
payload shapes were read from the live Gramian account.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx
import pytest

from app.domain.common.errors import PermanentError, TransientError
from app.domain.ports import JobQuery
from app.infrastructure.sources.workable import WorkableSource, parse_workable_url

pytestmark = pytest.mark.unit

ACCOUNT = "gramian"

_PLACES = [
    {"city": "", "country": "United Kingdom", "countryCode": "GB", "hidden": False},
    {"city": "", "country": "Egypt", "countryCode": "EG", "hidden": False},
    {"city": "", "country": "Secret", "countryCode": "XX", "hidden": True},
]

_LISTED = {
    "id": 1,
    "shortcode": "3630C28B2A",
    "title": "Machine Learning Research & Engineering Specialist",
    "remote": True,
    "location": _PLACES[0],
    "locations": _PLACES,
    "published": "2026-10-26T00:00:00.000Z",
    "type": "contract",
    "department": ["Talent Solutions"],
    "workplace": "remote",
}

_DETAIL = {
    **_LISTED,
    "description": "<p>Build &amp; train models.</p>",
    "requirements": "<ul><li>Strong Python.</li></ul>",
    "benefits": "<p>Remote.</p>",
}


class _Sleeper:
    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


def _tick() -> float:
    _tick.now += 100.0  # type: ignore[attr-defined]
    return _tick.now  # type: ignore[attr-defined]


_tick.now = 0.0  # type: ignore[attr-defined]


def _source(handler: object, sleeper: _Sleeper | None = None) -> WorkableSource:
    return WorkableSource(
        ACCOUNT,
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),  # type: ignore[arg-type]
        rate_limit_per_host_rps=1000,
        clock=_tick,
        sleeper=sleeper or _Sleeper(),
        jitter=lambda: 0.0,
    )


def test_parse_url_reads_both_forms() -> None:
    assert parse_workable_url("https://apply.workable.com/gramian/j/3630C28B2A/") == (
        "gramian",
        "3630C28B2A",
    )
    assert parse_workable_url("https://apply.workable.com/j/3630C28B2A") == (
        None,
        "3630C28B2A",
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/gramian/j/3630C28B2A",
        "https://apply.workable.com/gramian/",
        "https://apply.workable.com/gramian/j/",
        "https://apply.workable.com/gramian/j/no",
    ],
)
def test_parse_url_refuses_anything_else(url: str) -> None:
    with pytest.raises(PermanentError):
        parse_workable_url(url)


async def test_search_maps_the_listing_and_keeps_every_country() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"results": [_LISTED], "total": 1})

    jobs = await _source(handler).search(JobQuery(keywords=("ml",)))

    assert seen[0].method == "POST"
    assert str(seen[0].url) == f"https://apply.workable.com/api/v3/accounts/{ACCOUNT}/jobs"
    assert len(jobs) == 1
    job = jobs[0]
    assert job.source == "workable"
    assert job.external_id == "3630C28B2A"
    assert job.url == "https://apply.workable.com/gramian/j/3630C28B2A"
    assert job.title == "Machine Learning Research & Engineering Specialist"
    assert job.company_raw == ACCOUNT
    assert job.location_raw == "United Kingdom; Egypt"  # the hidden one is not shown
    assert job.remote is True
    assert job.employment_type == "contract"
    assert job.posted_at == datetime(2026, 10, 26, tzinfo=UTC)
    assert job.description_html == ""  # the listing carries none, and none is invented
    # Department/workplace/type are posting metadata, not candidate skills;
    # they stay in raw and never become tags, or screening and ranking would
    # compare "remote" and "contract" against the CV.
    assert job.tags == ()
    assert job.raw.get("department") == ["Talent Solutions"]


async def test_search_follows_the_next_page_token_up_to_the_limit() -> None:
    bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        bodies.append(body)
        if "token" not in body:
            return httpx.Response(200, json={"results": [_LISTED], "nextPage": "abc", "total": 2})
        return httpx.Response(
            200,
            json={"results": [{**_LISTED, "shortcode": "SECOND0001"}], "total": 2},
        )

    jobs = await _source(handler).search(JobQuery(keywords=(), limit=50))

    assert [job.external_id for job in jobs] == ["3630C28B2A", "SECOND0001"]
    assert bodies[1]["token"] == "abc"

    bodies.clear()
    capped = await _source(handler).search(JobQuery(keywords=(), limit=1))
    assert len(capped) == 1
    assert len(bodies) == 1  # the limit stopped the paging


async def test_search_refuses_a_payload_without_results() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"jobs": []})

    with pytest.raises(PermanentError, match="no results"):
        await _source(handler).search(JobQuery(keywords=()))


_SHORT_PAGE = '<html><head><meta name="subdomain" content="gramian"></head><body></body></html>'


async def test_get_job_resolves_the_account_of_a_short_url_from_its_page() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if "/api/" in str(request.url):
            return httpx.Response(200, json=_DETAIL)
        return httpx.Response(200, text=_SHORT_PAGE)

    job = await _source(handler).get_job("https://apply.workable.com/j/3630C28B2A")

    assert seen == [
        "https://apply.workable.com/j/3630C28B2A",
        f"https://apply.workable.com/api/v2/accounts/{ACCOUNT}/jobs/3630C28B2A",
    ]
    assert job.url == "https://apply.workable.com/gramian/j/3630C28B2A"
    assert "Build &amp; train models." in job.description_html
    assert "<h3>Requirements</h3>" in job.description_html
    assert "Strong Python" in job.description_html
    assert "<h3>Benefits</h3>" in job.description_html


async def test_a_short_url_page_without_an_account_is_refused() -> None:
    """The source's own account is never assumed to own the posting."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html><head></head></html>")

    with pytest.raises(PermanentError, match="names no account"):
        await _source(handler).get_job("https://apply.workable.com/j/3630C28B2A")


async def test_get_job_uses_the_account_in_a_long_url() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=_DETAIL)

    await _source(handler).get_job("https://apply.workable.com/other/j/3630C28B2A")

    assert seen == ["https://apply.workable.com/api/v2/accounts/other/jobs/3630C28B2A"]


async def test_a_missing_posting_is_permanent_and_a_5xx_is_transient() -> None:
    def gone(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={})

    def broken(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    url = "https://apply.workable.com/gramian/j/3630C28B2A"
    with pytest.raises(PermanentError):
        await _source(gone).get_job(url)
    with pytest.raises(TransientError):
        await _source(broken).get_job(url)


async def test_a_throttle_is_retried_then_succeeds() -> None:
    calls = {"n": 0}
    sleeper = _Sleeper()

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "3"})
        return httpx.Response(200, json=_DETAIL)

    job = await _source(handler, sleeper).get_job("https://apply.workable.com/gramian/j/3630C28B2A")

    assert job.external_id == "3630C28B2A"
    assert sleeper.delays == [3.0]


async def test_a_throttle_that_never_clears_is_transient() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429)

    with pytest.raises(TransientError, match="did not clear"):
        await _source(handler).get_job("https://apply.workable.com/gramian/j/3630C28B2A")


async def test_the_source_needs_no_credentials() -> None:
    source = _source(lambda request: httpx.Response(200, json={}))
    assert source.requires_credentials is False
    assert await source.is_configured() is True
    assert await source.supports_application() is True
