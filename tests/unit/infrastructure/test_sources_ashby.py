"""The Ashby boards adapter, against a mocked API.

No network: `httpx.MockTransport` serves the public
posting API shapes, and the clock and sleeper are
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
from app.infrastructure.sources.ashby import AshbySource

pytestmark = pytest.mark.unit

BOARD_SLUG = "acme"

_LISTING = {
    "jobs": [
        {
            "id": "abc-123",
            "title": "Senior Engineer",
            "jobUrl": f"https://jobs.ashbyhq.com/{BOARD_SLUG}/abc-123",
            "location": "San Francisco",
            "descriptionPlain": "Build the platform. Requires Python.",
            "publishedAt": "2026-01-15T10:30:00Z",
            "workplaceType": "Remote",
            "secondaryLocations": [{"location": "Germany"}],
            "compensation": {
                "compensationTiers": [
                    {
                        "components": [
                            {
                                "compensationType": "Salary",
                                "interval": "1 YEAR",
                                "minValue": 100000,
                                "maxValue": 150000,
                                "currencyCode": "USD",
                            },
                        ],
                    },
                ],
            },
        },
        {
            "id": "def-456",
            "title": "Product Designer",
            "jobUrl": f"https://jobs.ashbyhq.com/{BOARD_SLUG}/def-456",
            "location": "Berlin",
            "descriptionPlain": "Design the product.",
            "publishedAt": "2026-02-01T08:00:00Z",
            "workplaceType": "Onsite",
            "compensation": None,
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
    board_slug: str = BOARD_SLUG,
    sleeper: _Sleeper | None = None,
    jitter: Callable[[], float] | None = None,
) -> AshbySource:
    return AshbySource(
        board_slug,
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
    assert len(jobs) == 2
    assert jobs[0].source == "ashby"
    assert jobs[0].external_id == "abc-123"
    assert jobs[0].title == "Senior Engineer"
    assert jobs[0].url == f"https://jobs.ashbyhq.com/{BOARD_SLUG}/abc-123"
    assert "Requires Python" in jobs[0].description_html
    assert jobs[0].company_raw == "Acme"
    assert jobs[0].location_raw == "San Francisco · Germany · Remote"
    assert jobs[0].remote is True
    assert jobs[0].salary_raw == "100000-150000"
    assert jobs[0].currency_raw == "USD"
    assert jobs[0].posted_at == datetime(2026, 1, 15, 10, 30, tzinfo=UTC)
    assert jobs[0].raw["id"] == "abc-123"
    assert jobs[1].remote is False
    assert jobs[1].salary_raw is None
    assert jobs[1].currency_raw is None


async def test_search_requests_the_board_with_compensation() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=_LISTING)

    source = _source(httpx.MockTransport(handler))
    await source.search(JobQuery(keywords=("x",)))
    assert f"/posting-api/job-board/{BOARD_SLUG}" in seen[0]
    assert "includeCompensation=true" in seen[0]


async def test_a_monthly_salary_is_annualized() -> None:
    listing = {
        "jobs": [
            {
                "id": "abc-123",
                "title": "Senior Engineer",
                "jobUrl": f"https://jobs.ashbyhq.com/{BOARD_SLUG}/abc-123",
                "compensation": {
                    "compensationTiers": [
                        {
                            "components": [
                                {
                                    "compensationType": "Salary",
                                    "interval": "1 MONTH",
                                    "minValue": 10000,
                                    "maxValue": 12000,
                                    "currencyCode": "EUR",
                                },
                            ],
                        },
                    ],
                },
            },
        ],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=listing)

    source = _source(httpx.MockTransport(handler))
    jobs = await source.search(JobQuery(keywords=("x",)))
    assert jobs[0].salary_raw == "120000-144000"
    assert jobs[0].currency_raw == "EUR"


async def test_an_equity_component_is_not_read_as_salary() -> None:
    """An `EquityPercentage` component carries a summary, not a
    range, and reading it as salary would report a percentage
    as an annual figure."""
    listing = {
        "jobs": [
            {
                "id": "abc-123",
                "title": "Senior Engineer",
                "jobUrl": f"https://jobs.ashbyhq.com/{BOARD_SLUG}/abc-123",
                "compensation": {
                    "compensationTiers": [
                        {
                            "components": [
                                {
                                    "compensationType": "EquityPercentage",
                                    "summary": "0.1%",
                                },
                            ],
                        },
                    ],
                },
            },
        ],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=listing)

    source = _source(httpx.MockTransport(handler))
    jobs = await source.search(JobQuery(keywords=("x",)))
    assert jobs[0].salary_raw is None
    assert jobs[0].currency_raw is None


async def test_a_component_without_an_interval_is_not_annualized() -> None:
    """A nested component with no interval of its own is unusable,
    not defaulted: annualizing it would guess a cadence."""
    listing = {
        "jobs": [
            {
                "id": "abc-123",
                "title": "Senior Engineer",
                "jobUrl": f"https://jobs.ashbyhq.com/{BOARD_SLUG}/abc-123",
                "compensation": {
                    "compensationTiers": [
                        {
                            "components": [
                                {
                                    "compensationType": "Salary",
                                    "minValue": 100000,
                                    "maxValue": 150000,
                                    "currencyCode": "USD",
                                },
                            ],
                        },
                    ],
                },
            },
        ],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=listing)

    source = _source(httpx.MockTransport(handler))
    jobs = await source.search(JobQuery(keywords=("x",)))
    assert jobs[0].salary_raw is None


async def test_get_job_fetches_the_full_posting() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_LISTING)

    source = _source(httpx.MockTransport(handler))
    job = await source.get_job(f"https://jobs.ashbyhq.com/{BOARD_SLUG}/abc-123")
    assert job.external_id == "abc-123"
    assert job.title == "Senior Engineer"
    assert "Requires Python" in job.description_html
    assert job.salary_raw == "100000-150000"


async def test_get_job_rejects_a_different_board() -> None:
    source = _source(httpx.MockTransport(lambda request: httpx.Response(200, json=_LISTING)))
    with pytest.raises(PermanentError):
        await source.get_job("https://jobs.ashbyhq.com/other/abc-123")


async def test_get_job_rejects_an_unknown_posting() -> None:
    source = _source(httpx.MockTransport(lambda request: httpx.Response(200, json=_LISTING)))
    with pytest.raises(PermanentError):
        await source.get_job(f"https://jobs.ashbyhq.com/{BOARD_SLUG}/nope")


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


async def test_supports_application_is_true() -> None:
    source = _source(httpx.MockTransport(lambda request: httpx.Response(200, json=_LISTING)))
    assert await source.supports_application() is True


async def test_an_empty_board_slug_is_unconfigured() -> None:
    source = _source(
        httpx.MockTransport(lambda request: httpx.Response(200, json=_LISTING)),
        board_slug="",
    )
    assert await source.is_configured() is False
    assert source.requires_credentials is False


class _Ticking:
    """A clock the test moves by hand."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def test_queries_of_one_pass_share_one_board_fetch_until_it_goes_stale() -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(200, json=_LISTING)

    clock = _Ticking()
    source = AshbySource(
        BOARD_SLUG,
        company="Acme",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        rate_limit_per_host_rps=1000,
        monotonic=clock,
        sleeper=_Sleeper(),
    )

    first = await source.search(JobQuery(keywords=("python",)))
    second = await source.search(JobQuery(keywords=("ai",)))
    assert len(requests) == 1
    assert [j.external_id for j in second] == [j.external_id for j in first]

    clock.now += 500
    await source.search(JobQuery(keywords=("python",)))
    assert len(requests) == 2


async def test_queries_that_arrive_together_still_fetch_the_board_once() -> None:
    import asyncio

    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(200, json=_LISTING)

    source = AshbySource(
        BOARD_SLUG,
        company="Acme",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        rate_limit_per_host_rps=1000,
        monotonic=_Ticking(),
        sleeper=_Sleeper(),
    )

    results = await asyncio.gather(*(source.search(JobQuery(keywords=(w,))) for w in "abcd"))

    assert len(requests) == 1
    assert all(len(r) == 2 for r in results)


async def test_looking_up_many_postings_fetches_the_board_once() -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(200, json=_LISTING)

    source = AshbySource(
        BOARD_SLUG,
        company="Acme",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        rate_limit_per_host_rps=1000,
        monotonic=_Ticking(),
        sleeper=_Sleeper(),
    )

    first = await source.get_job(f"https://jobs.ashbyhq.com/{BOARD_SLUG}/abc-123")
    second = await source.get_job(f"https://jobs.ashbyhq.com/{BOARD_SLUG}/def-456")

    assert (first.external_id, second.external_id) == ("abc-123", "def-456")
    assert len(requests) == 1


def _posting(**changes: object) -> dict:
    base = {
        "id": "p1",
        "title": "Engineer",
        "jobUrl": f"https://jobs.ashbyhq.com/{BOARD_SLUG}/p1",
        "descriptionPlain": "Work.",
    }
    return {**base, **changes}


async def _search(*postings: object) -> list:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"jobs": postings}))
    return await _source(transport).search(JobQuery(keywords=("x",)))


async def test_postings_without_identity_are_skipped_and_a_non_object_posting_is_malformed() -> (
    None
):
    jobs = await _search(_posting(id=""), _posting(jobUrl=""), _posting())

    assert [j.external_id for j in jobs] == ["p1"]
    with pytest.raises(PermanentError):
        await _search("not an object")


async def test_a_body_that_is_not_json_or_not_an_object_is_permanent() -> None:
    for response in (httpx.Response(200, text="<html>"), httpx.Response(200, json=[1, 2])):
        source = _source(httpx.MockTransport(lambda request, r=response: r))
        with pytest.raises(PermanentError):
            await source.search(JobQuery(keywords=("x",)))


async def test_closing_the_source_releases_the_client_it_made_itself() -> None:
    source = AshbySource(BOARD_SLUG, company="Acme")

    assert source._http() is source._http()
    await source.close()
    assert source._client is None
    await source.close()


async def test_a_url_that_is_not_an_ashby_posting_is_permanent() -> None:
    source = _source(httpx.MockTransport(lambda request: httpx.Response(200, json=_LISTING)))

    with pytest.raises(PermanentError):
        await source.get_job("https://example.com/not-ashby")


def _salary(**component: object) -> dict:
    tier = {"components": [{"compensationType": "Salary", "interval": "1 YEAR", **component}]}
    return {"compensationTiers": [tier]}


async def test_salary_bounds_that_are_odd_are_read_safely() -> None:
    cases = {
        "one bound": (_salary(minValue=90000, currencyCode="USD"), "90000", "USD"),
        "string numbers": (_salary(minValue="80000.5", maxValue="90000"), "80000.5-90000", None),
        "bad string": (_salary(minValue="lots", currencyCode="USD"), None, None),
        "blank string": (_salary(minValue="  ", currencyCode="USD"), None, None),
        "negative": (_salary(minValue=-5, currencyCode="USD"), None, None),
        "boolean": (_salary(minValue=True, currencyCode="USD"), None, None),
        "a list": (_salary(minValue=[1], currencyCode="USD"), None, None),
        "tiers not a list": ({"compensationTiers": "x"}, None, None),
        "tier not an object": ({"compensationTiers": ["x"]}, None, None),
    }
    for name, (compensation, salary, currency) in cases.items():
        (job,) = await _search(_posting(compensation=compensation))
        expected_currency = currency if salary else None
        assert (job.salary_raw, job.currency_raw) == (salary, expected_currency), name


async def test_components_that_are_not_objects_are_ignored() -> None:
    tier = {"components": ["x", {"compensationType": "Salary", "interval": "1 YEAR"}]}

    (job,) = await _search(_posting(compensation={"compensationTiers": [tier]}))

    assert job.salary_raw is None


async def test_location_is_built_from_postal_parts_without_repeating_the_country() -> None:
    address = {"postalAddress": {"addressLocality": "London", "addressCountry": "UK"}}
    (job,) = await _search(
        _posting(
            location="London, UK",
            address=address,
            secondaryLocations=[
                "junk",
                {"location": "Paris", "address": {"postalAddress": {"addressCountry": "France"}}},
                {"location": "  "},
            ],
        )
    )

    assert job.location_raw == "London, UK · London · Paris · France"
    (bare,) = await _search(_posting(address={"postalAddress": "nope"}, secondaryLocations="x"))
    assert not bare.location_raw


async def test_the_work_model_falls_back_to_is_remote_and_otherwise_is_unknown() -> None:
    hybrid, flag, unknown = await _search(
        _posting(id="a", isRemote=True, workplaceType="Hybrid"),
        _posting(id="b", isRemote=True),
        _posting(id="c"),
    )

    assert (hybrid.remote, flag.remote, unknown.remote) == (False, True, None)


async def test_a_publish_time_that_cannot_be_read_is_left_unset() -> None:
    bad, missing = await _search(
        _posting(id="a", publishedAt="yesterday"), _posting(id="b", publishedAt=None)
    )

    assert bad.posted_at is None and missing.posted_at is None
