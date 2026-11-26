"""The SerpAPI Google Jobs adapter, against a mocked API.

No network: `httpx.MockTransport` serves the Google Jobs shapes, and the
clock, sleeper, jitter and monotonic source are injected, so pagination
bounds, rate-limit backoff and pacing are observable without waiting real
time.

The suite is deliberately loud about three things, because each was a real
defect once: pagination terminates, a 429 is never permanent, and the API key
never travels in a URL.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from app.domain.common.errors import PermanentError, TransientError
from app.domain.ports import JobQuery
from app.infrastructure.sources.client import backoff_for_response, backoff_seconds
from app.infrastructure.sources.serpapi import (
    MAX_PAGES,
    PAGE_SIZE,
    SerpApiGoogleJobsSource,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 10, 6, 12, tzinfo=UTC)
RECENT = datetime(2026, 10, 1, tzinfo=UTC)


class _Sleeper:
    """Records delays instead of sleeping."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


def _result(index: int, **extra: Any) -> dict[str, Any]:
    """One Google Jobs result, shaped the way the provider returns it."""
    item: dict[str, Any] = {
        "job_id": f"job-{index}",
        "title": f"Role {index}",
        "company_name": "Example",
        "location": "Egypt",
        "link": f"https://jobs.example.test/{index}",
        "detected_extensions": {"posted_at": "1 day ago"},
    }
    item.update(extra)
    return item


def _page(*items: dict[str, Any]) -> dict[str, Any]:
    return {"jobs_results": list(items)}


def _full_page(tag: str) -> dict[str, Any]:
    return _page(*[_result(f"{tag}-{index}") for index in range(PAGE_SIZE)])


def _source(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    key: str = "test-key",
    sleeper: _Sleeper | None = None,
    max_pages: int | None = None,
) -> SerpApiGoogleJobsSource:
    """A source with pacing disabled and every clock pinned.

    The client is injected, so nothing here opens a socket and nothing has
    to be closed twice.
    """
    return SerpApiGoogleJobsSource(
        key,
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        clock=lambda: NOW,
        jitter=lambda: 0.5,
        sleeper=sleeper or _Sleeper(),
        **({"max_pages": max_pages} if max_pages is not None else {}),
    )


# ---------------------------------------------------------------------------
# Task 1 — the pagination loop terminates
# ---------------------------------------------------------------------------


async def test_a_page_that_maps_nothing_ends_the_search() -> None:
    """A page whose results all fail to map stops the loop at once.

    Each page returns ten results with no title, so nothing maps: without
    the progress guard discovery would ask for page after page of the same
    dead shape against a metered endpoint.
    """
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        dead = [_result(f"dead-{index}", title="") for index in range(10)]
        return httpx.Response(200, json=_page(*dead))

    source = _source(handler)

    jobs = await source.search(JobQuery(keywords=("engineer",), limit=50))

    assert jobs == []
    assert calls == 1


async def test_the_page_cap_bounds_a_search_that_never_fills_the_limit() -> None:
    """Every page yields one new job and never reaches the limit.

    A short-page break cannot fire — each page holds ten results — so the
    only thing that ends this search is the hard cap. Without it a query
    whose postings all map would page until the quota ran out.
    """
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        results = [_result(f"{calls}-{index}", title="") for index in range(10)]
        results[0] = _result(f"unique-{calls}")
        return httpx.Response(200, json=_page(*results))

    source = _source(handler)

    jobs = await source.search(JobQuery(keywords=("engineer",), limit=500))

    assert [job.url for job in jobs] == [
        f"https://jobs.example.test/unique-{index}" for index in range(1, MAX_PAGES + 1)
    ]
    assert calls == MAX_PAGES


async def test_a_page_that_adds_nothing_new_stops_the_loop() -> None:
    """A repeat page ends the search: the next one would repeat it again."""
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        # Every page answers with the same ten postings.
        return httpx.Response(200, json=_full_page("same"))

    source = _source(handler)

    jobs = await source.search(JobQuery(keywords=("engineer",), limit=50))

    assert len(jobs) == PAGE_SIZE
    assert calls == 2


async def test_a_normal_run_collects_up_to_the_discovery_limit() -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        count = PAGE_SIZE if calls == 1 else 1
        return httpx.Response(
            200, json=_page(*[_result(f"{calls}-{i}") for i in range(count)])
        )

    source = _source(handler)

    jobs = await source.search(JobQuery(keywords=("engineer",), limit=11))

    assert len(jobs) == 11
    assert calls == 2


async def test_pagination_advances_by_the_page_size() -> None:
    """`start` counts results, not the caller's discovery limit.

    A `start` step of `query.limit` with `num=10` skips results the caller
    never sees, so the two settings must move together.
    """
    starts: list[str] = []
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        starts.append(request.url.params.get("start", ""))
        return httpx.Response(
            200, json=_page(*[_result(f"{calls}-{i}") for i in range(PAGE_SIZE)])
        )

    source = _source(handler)

    await source.search(JobQuery(keywords=("engineer",), limit=50))

    assert starts == [str(index * PAGE_SIZE) for index in range(MAX_PAGES)]


# ---------------------------------------------------------------------------
# Task 2 — remote, salary, and a post date that survives `since`
# ---------------------------------------------------------------------------


async def test_work_from_home_maps_to_remote() -> None:
    source = _source(
        lambda _: httpx.Response(
            200,
            json=_page(
                _result(
                    1,
                    detected_extensions={
                        "posted_at": "1 day ago",
                        "work_from_home": True,
                    },
                )
            ),
        )
    )

    jobs = await source.search(JobQuery(keywords=("engineer",)))

    assert jobs[0].remote is True


async def test_an_explicit_not_work_from_home_maps_to_false() -> None:
    """A posting that says "not remote" is on-site, not unknown."""

    def handler(request: httpx.Request) -> httpx.Response:
        payload = _page(_result(1, detected_extensions={"posted_at": "1 day ago"}))
        payload["jobs_results"][0]["detected_extensions"]["work_from_home"] = False
        return httpx.Response(200, json=payload)

    source = _source(handler)

    jobs = await source.search(JobQuery(keywords=("engineer",)))

    assert jobs[0].remote is False


async def test_an_absent_work_from_home_stays_unknown() -> None:
    """Absent is `None`, never `False`: a guess here filters postings out."""

    def handler(request: httpx.Request) -> httpx.Response:
        payload = _page(_result(1))
        payload["jobs_results"][0]["detected_extensions"].pop("posted_at")
        payload["jobs_results"][0]["detected_extensions"]["schedule_type"] = "Full-time"
        return httpx.Response(200, json=payload)

    source = _source(handler)

    jobs = await source.search(JobQuery(keywords=("engineer",)))

    assert jobs[0].remote is None


async def test_a_salary_extension_maps_to_the_salary_fields() -> None:
    """A disclosed salary reaches the parser, so `require_disclosed_salary`
    has something to accept."""
    source = _source(
        lambda _: httpx.Response(
            200,
            json=_page(
                _result(
                    1,
                    detected_extensions={
                        "posted_at": "1 day ago",
                        "salary": "$120,000 - $150,000 a year",
                        "salary_currency": "USD",
                    },
                )
            ),
        )
    )

    jobs = await source.search(JobQuery(keywords=("engineer",)))

    assert jobs[0].salary_raw == "$120,000 - $150,000 a year"
    assert jobs[0].currency_raw == "USD"


async def test_an_absent_salary_extension_keeps_both_salary_fields_none() -> None:
    source = _source(lambda _: httpx.Response(200, json=_page(_result(1))))

    jobs = await source.search(JobQuery(keywords=("engineer",)))

    assert jobs[0].salary_raw is None
    assert jobs[0].currency_raw is None


async def test_a_salary_chip_in_extensions_is_used_when_no_extension_holds_it() -> None:
    source = _source(
        lambda _: httpx.Response(
            200,
            json=_page(_result(1, extensions=["Full-time", "$120K - $150K a year"])),
        )
    )

    jobs = await source.search(JobQuery(keywords=("engineer",)))

    assert jobs[0].salary_raw == "$120K - $150K a year"


async def test_the_freshest_postings_survive_the_freshness_cutoff() -> None:
    """ "Just posted" and "Today" are the newest postings there are."""
    source = _source(
        lambda _: httpx.Response(
            200,
            json=_page(
                _result(1, detected_extensions={"posted_at": "Just posted"}),
                _result(2, detected_extensions={"posted_at": "Today"}),
            ),
        )
    )

    jobs = await source.search(JobQuery(keywords=("engineer",), since=RECENT))

    assert [job.posted_at for job in jobs] == [NOW, NOW]


async def test_an_unreadable_age_is_kept_rather_than_dropped() -> None:
    """An age label the parser cannot read is unknown, not a reason to throw
    the posting away."""

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_page(
                _result(1, detected_extensions={"posted_at": "recently"}),
                _result(2, detected_extensions={"posted_at": ""}),
                _result(3, detected_extensions={"posted_at": None}),
            ),
        )

    source = _source(handler)

    jobs = await source.search(JobQuery(keywords=("engineer",), since=RECENT))

    assert [job.url for job in jobs] == [
        "https://jobs.example.test/1",
        "https://jobs.example.test/2",
        "https://jobs.example.test/3",
    ]
    assert all(job.posted_at is None for job in jobs)


async def test_a_moments_ago_label_is_the_newest_posting() -> None:
    """ "A moment ago" is an age the reader understands, not one it drops."""
    source = _source(
        lambda _: httpx.Response(
            200,
            json=_page(_result(1, detected_extensions={"posted_at": "a moment ago"})),
        )
    )

    jobs = await source.search(JobQuery(keywords=("engineer",), since=RECENT))

    assert [job.posted_at for job in jobs] == [NOW]


async def test_an_indeterminate_age_is_still_dropped_when_it_is_in_the_past() -> None:
    """A parseable age older than the cutoff is still outside the window."""
    source = _source(
        lambda _: httpx.Response(
            200,
            json=_page(_result(1, detected_extensions={"posted_at": "2 weeks ago"})),
        )
    )

    jobs = await source.search(JobQuery(keywords=("engineer",), since=RECENT))

    assert jobs == []


async def test_a_plus_age_means_at_least_that_old() -> None:
    """ "30+ days ago" is an age, not an unreadable label."""
    source = _source(
        lambda _: httpx.Response(
            200,
            json=_page(_result(1, detected_extensions={"posted_at": "30+ days ago"})),
        )
    )

    jobs = await source.search(JobQuery(keywords=("engineer",), since=RECENT))

    assert jobs == []


# ---------------------------------------------------------------------------
# Task 3 — a throttled response is transient, and pacing spaces requests
# ---------------------------------------------------------------------------


async def test_a_rate_limit_is_retried_and_then_served() -> None:
    sleeper = _Sleeper()
    responses = [
        httpx.Response(429, headers={"Retry-After": "2"}),
        httpx.Response(200, json=_full_page("ok")),
    ]

    def handler(_: httpx.Request) -> httpx.Response:
        # The first answer is the throttle; the page after it is the one the
        # adapter reads, and a page beyond it would only repeat it.
        return (
            responses.pop(0)
            if responses
            else httpx.Response(200, json=_full_page("ok"))
        )

    source = _source(handler, sleeper=sleeper)

    jobs = await source.search(JobQuery(keywords=("engineer",), limit=PAGE_SIZE))

    assert len(jobs) == PAGE_SIZE
    assert sleeper.delays == [2.0]


async def test_a_rate_limit_without_the_header_uses_the_own_backoff() -> None:
    sleeper = _Sleeper()
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429)
        return httpx.Response(200, json=_page(_result(1)))

    source = _source(handler, sleeper=sleeper)

    jobs = await source.search(JobQuery(keywords=("engineer",)))

    assert len(jobs) == 1
    assert sleeper.delays == [1.0]


async def test_a_rate_limit_that_never_clears_is_transient_and_bounded() -> None:
    """Bounded retries, capped exponential backoff, and a transient class:
    a throttled search must never read as "this source is broken"."""
    sleeper = _Sleeper()
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429)

    source = _source(handler, sleeper=sleeper)

    with pytest.raises(TransientError) as raised:
        await source.search(JobQuery(keywords=("engineer",)))

    assert not isinstance(raised.value, PermanentError)
    assert calls == 3
    assert sleeper.delays == [1.0, 2.0]


async def test_a_server_error_is_transient() -> None:
    source = _source(lambda _: httpx.Response(503))

    with pytest.raises(TransientError):
        await source.search(JobQuery(keywords=("engineer",)))


async def test_a_client_error_is_permanent() -> None:
    source = _source(lambda _: httpx.Response(404))

    with pytest.raises(PermanentError):
        await source.search(JobQuery(keywords=("engineer",)))


async def test_a_redirect_is_refused_rather_than_followed() -> None:
    """Leaving the endpoint is an error, never an instruction to follow."""
    source = _source(
        lambda _: httpx.Response(
            301, headers={"Location": "https://example.test/moved"}
        )
    )

    with pytest.raises(PermanentError, match="redirect"):
        await source.search(JobQuery(keywords=("engineer",)))


async def test_a_network_error_is_transient() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    source = _source(handler)

    with pytest.raises(TransientError):
        await source.search(JobQuery(keywords=("engineer",)))


async def test_the_rate_limiter_spaces_requests() -> None:
    sleeper = _Sleeper()

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"jobs_results": []})

    source = SerpApiGoogleJobsSource(
        "test-key",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        clock=lambda: NOW,
        rate_limit_per_host_rps=2.0,
        monotonic=lambda: 10.0,
        sleeper=sleeper,
    )

    await source.search(JobQuery(keywords=("engineer",)))
    await source.search(JobQuery(keywords=("engineer",)))

    assert sleeper.delays == [0.5]


# ---------------------------------------------------------------------------
# Task 4 — the key travels in a header, and an owned client is closed
# ---------------------------------------------------------------------------


async def test_the_api_key_travels_in_a_header_not_a_url() -> None:
    seen: list[tuple[str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), dict(request.headers)))
        return httpx.Response(200, json={"jobs_results": []})

    source = _source(handler)

    await source.search(JobQuery(keywords=("engineer",)))

    url, headers = seen[0]
    assert "api_key" not in url
    assert "test-key" not in url
    assert headers.get("x-api-key") == "test-key"


async def test_an_owned_client_is_closed_by_close() -> None:
    source = SerpApiGoogleJobsSource("test-key", clock=lambda: NOW)
    built = source._http()

    await source.close()

    assert built.is_closed


async def test_close_is_idempotent() -> None:
    source = SerpApiGoogleJobsSource("test-key", clock=lambda: NOW)

    await source.close()
    await source.close()


async def test_an_injected_client_is_left_to_its_owner() -> None:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200))
    )
    source = SerpApiGoogleJobsSource("test-key", client=client, clock=lambda: NOW)

    await source.close()

    assert not client.is_closed
    await client.aclose()


async def test_an_owned_client_never_follows_a_redirect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The key is a header now, so a redirect could carry it onward."""
    built: dict[str, httpx.AsyncClient] = {}

    def build(
        *,
        timeout: float = 30.0,
        follow_redirects: bool = True,
    ) -> httpx.AsyncClient:
        client = httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=follow_redirects,
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    307, headers={"Location": "https://example.test/x"}
                )
            ),
        )
        built["client"] = client
        return client

    monkeypatch.setattr("app.infrastructure.sources.serpapi.build_source_client", build)
    source = SerpApiGoogleJobsSource("test-key", clock=lambda: NOW)

    with pytest.raises(PermanentError, match="redirect"):
        await source.search(JobQuery(keywords=("engineer",)))

    assert built["client"].follow_redirects is False


# ---------------------------------------------------------------------------
# The shared backoff helpers
# ---------------------------------------------------------------------------


def test_the_exponential_backoff_grows_and_stays_capped() -> None:
    assert [backoff_seconds(2.0, n, cap=30.0, rng=lambda: 0.5) for n in range(5)] == [
        2.0,
        4.0,
        8.0,
        16.0,
        30.0,
    ]


def test_the_jitter_spreads_the_delay() -> None:
    assert backoff_seconds(4.0, 0, cap=30.0, rng=lambda: 0.0) == 2.0
    assert backoff_seconds(4.0, 0, cap=30.0, rng=lambda: 0.5) == 4.0
    assert backoff_seconds(4.0, 0, cap=30.0, rng=lambda: 0.9) == 5.6


def test_a_stated_retry_after_wins_and_is_capped() -> None:
    response = httpx.Response(429, headers={"Retry-After": "600"})

    assert backoff_for_response(response, 1.0, 0, cap=30.0, rng=lambda: 0.5) == 30.0


def test_an_unreadable_retry_after_falls_back_to_the_backoff() -> None:
    response = httpx.Response(
        429, headers={"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}
    )

    assert backoff_for_response(response, 1.0, 0, cap=30.0, rng=lambda: 0.5) == 1.0


async def test_an_unconfigured_source_is_a_noop() -> None:
    source = _source(lambda _: httpx.Response(200, json=_page()), key=" ")

    assert not await source.is_configured()
    assert await source.search(JobQuery(keywords=("engineer",))) == []


async def test_a_query_without_keywords_is_permanent() -> None:
    source = _source(lambda _: httpx.Response(200, json=_page()))

    with pytest.raises(PermanentError, match="at least one keyword"):
        await source.search(JobQuery(keywords=("",)))


async def test_a_malformed_payload_is_permanent() -> None:
    source = _source(lambda _: httpx.Response(200, json={"jobs_results": "oops"}))

    with pytest.raises(PermanentError, match="jobs_results"):
        await source.search(JobQuery(keywords=("engineer",)))


async def test_a_non_object_payload_is_permanent() -> None:
    source = _source(lambda _: httpx.Response(200, json=["oops"]))

    with pytest.raises(PermanentError):
        await source.search(JobQuery(keywords=("engineer",)))
