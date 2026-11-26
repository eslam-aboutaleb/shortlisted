"""The Remote OK board-wide source, against a mocked API.

No network: `httpx.MockTransport` serves the feed's real shape (a legal
notice object first, then postings), so notice-skipping, attribution,
salary handling and throttling are observable without waiting.
"""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from app.domain.common.errors import PermanentError, TransientError
from app.domain.ports import JobQuery
from app.infrastructure.sources.remoteok import USER_AGENT, RemoteOkSource

pytestmark = pytest.mark.unit

_LEGAL = {
    "last_updated": 1795707628,
    "legal": "API Terms of Service: link back to Remote OK.",
}


def _posting(slug: str = "dev-acme-1", **over: object) -> dict[str, object]:
    return {
        "slug": slug,
        "id": "1138149",
        "epoch": "1795617609",
        "date": "2026-11-25T14:40:09+00:00",
        "company": "Acme",
        "position": "Backend Engineer",
        "tags": ["python", "backend"],
        "description": "<p>Build it.</p>",
        "location": "Worldwide",
        "salary_min": 51000,
        "salary_max": 70000,
        "apply_url": "https://employer.example/apply",
        "url": f"https://remoteOK.com/remote-jobs/{slug}",
        **over,
    }


class _Sleeper:
    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


def _source(
    handler: httpx.MockTransport, sleeper: _Sleeper | None = None
) -> RemoteOkSource:
    return RemoteOkSource(
        client=httpx.AsyncClient(transport=handler),
        rate_limit_per_host_rps=0,
        sleeper=sleeper or _Sleeper(),
        jitter=lambda: 0.0,
    )


def _serving(payload: object) -> httpx.MockTransport:
    return httpx.MockTransport(lambda request: httpx.Response(200, json=payload))


async def test_the_legal_notice_is_skipped_and_postings_are_mapped() -> None:
    source = _source(_serving([_LEGAL, _posting()]))
    jobs = await source.search(JobQuery(keywords=("x",)))
    assert len(jobs) == 1
    job = jobs[0]
    assert job.source == "remoteok"
    assert job.external_id == "1138149"
    assert job.title == "Backend Engineer"
    assert job.company_raw == "Acme"
    assert job.location_raw == "Worldwide"
    assert job.remote is True
    assert job.tags == ("python", "backend")
    assert job.posted_at == datetime(2026, 11, 25, 14, 40, 9, tzinfo=UTC)
    assert job.salary_raw == "$51,000 - $70,000"


async def test_a_feed_without_the_notice_still_parses() -> None:
    jobs = await _source(_serving([_posting()])).search(JobQuery(keywords=("x",)))
    assert len(jobs) == 1
    assert "remoteok_terms" not in jobs[0].raw


async def test_attribution_is_kept_the_page_url_and_the_terms() -> None:
    """The terms ask for a link back and a credit; both stay on the posting."""
    jobs = await _source(_serving([_LEGAL, _posting()])).search(
        JobQuery(keywords=("x",))
    )
    assert jobs[0].url == "https://remoteOK.com/remote-jobs/dev-acme-1"
    assert jobs[0].raw["remoteok_terms"] == _LEGAL["legal"]
    assert jobs[0].raw["apply_url"] == "https://employer.example/apply"


async def test_zero_salary_is_undisclosed_not_a_zero_dollar_range() -> None:
    jobs = await _source(
        _serving(
            [
                _posting(salary_min=0, salary_max=0),
                _posting("b", id="2", salary_min=0, salary_max=None),
            ]
        )
    ).search(JobQuery(keywords=("x",)))
    assert jobs[0].salary_raw is None
    assert jobs[1].salary_raw is None


async def test_one_sided_salary_is_carried_as_the_one_figure() -> None:
    jobs = await _source(_serving([_posting(salary_min=0, salary_max=90000)])).search(
        JobQuery(keywords=("x",))
    )
    assert jobs[0].salary_raw == "$90,000"


async def test_a_posting_without_title_or_url_is_dropped() -> None:
    jobs = await _source(
        _serving([_posting(position=""), _posting("c", url=""), _posting("d", id="9")])
    ).search(JobQuery(keywords=("x",)))
    assert [j.external_id for j in jobs] == ["9"]


async def test_the_epoch_is_used_when_the_date_is_unreadable() -> None:
    jobs = await _source(_serving([_posting(date="garbage")])).search(
        JobQuery(keywords=("x",))
    )
    assert jobs[0].posted_at == datetime.fromtimestamp(1795617609, tz=UTC)


async def test_an_identifying_user_agent_is_sent() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["user-agent"])
        return httpx.Response(200, json=[_posting()])

    await _source(httpx.MockTransport(handler)).search(JobQuery(keywords=("x",)))
    assert seen == [USER_AGENT]


async def test_get_job_matches_the_url_case_insensitively() -> None:
    source = _source(_serving([_LEGAL, _posting()]))
    job = await source.get_job("https://remoteok.com/remote-jobs/dev-acme-1")
    assert job.external_id == "1138149"
    with pytest.raises(PermanentError):
        await source.get_job("https://remoteok.com/remote-jobs/missing")


@pytest.mark.parametrize("payload", [{"jobs": []}, "text", [1, 2]])
async def test_a_malformed_payload_is_permanent(payload: object) -> None:
    with pytest.raises(PermanentError):
        await _source(_serving(payload)).search(JobQuery(keywords=("x",)))


async def test_a_non_json_body_is_permanent() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text="<html>"))
    with pytest.raises(PermanentError):
        await _source(transport).search(JobQuery(keywords=("x",)))


async def test_a_throttle_is_retried_then_succeeds() -> None:
    calls = {"n": 0}
    sleeper = _Sleeper()

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "7"})
        return httpx.Response(200, json=[_posting()])

    jobs = await _source(httpx.MockTransport(handler), sleeper).search(
        JobQuery(keywords=("x",))
    )
    assert len(jobs) == 1 and calls["n"] == 2
    assert sleeper.delays == [7.0]


async def test_a_throttle_that_never_clears_is_transient_and_bounded() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(429)

    with pytest.raises(TransientError):
        await _source(httpx.MockTransport(handler)).search(JobQuery(keywords=("x",)))
    assert calls["n"] == 3


@pytest.mark.parametrize(
    ("status", "error"), [(500, TransientError), (403, PermanentError)]
)
async def test_server_and_client_errors_are_classified(
    status: int, error: type
) -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(status))
    with pytest.raises(error):
        await _source(transport).search(JobQuery(keywords=("x",)))


async def test_a_transport_failure_is_transient() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    with pytest.raises(TransientError):
        await _source(httpx.MockTransport(handler)).search(JobQuery(keywords=("x",)))


async def test_it_needs_no_credentials_and_does_not_apply() -> None:
    source = _source(_serving([]))
    assert source.requires_credentials is False
    assert await source.is_configured() is True
    assert await source.supports_application() is False
