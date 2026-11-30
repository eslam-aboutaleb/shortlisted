"""Wuzzuf (experimental): the web-app endpoints' real shape and its break handling."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.domain.common.errors import BlockedError, PermanentError, TransientError
from app.domain.ports import JobQuery
from app.infrastructure.sources.wuzzuf import CONTENT_TYPE, WuzzufSource

pytestmark = pytest.mark.unit

ID = "d0b0d2cd-f484-446b-96e5-25744f6dcba1"


def _hit(ident: str = ID, company: str = "Acme") -> dict[str, object]:
    return {
        "type": "jobSearch",
        "id": ident,
        "attributes": {
            "computedFields": [
                {"name": "distance", "value": [-1]},
                {"name": "company_name", "value": [company]},
            ],
            "highlightedFields": [],
        },
    }


def _detail(ident: str = ID, **over: object) -> dict[str, object]:
    attributes = {
        "status": "active",
        "title": "AI / Machine Learning Engineer",
        "description": "<p>Build.</p>",
        "requirements": "<ul><li>Python</li></ul>",
        "salary": {
            "min": 10000,
            "max": 60000,
            "currency": {"id": 43, "name": "Egyptian Pound", "code": "EGP"},
            "period": {"id": 4, "name": "Per Month"},
        },
        "keywords": [{"name": "Machine Learning"}, {"name": "Python"}],
        "careerLevel": {"id": 3, "name": "Experienced"},
        "workplaceArrangement": {"id": 1, "displayedName": "Remote"},
        "location": {
            "country": {"name": "Egypt", "code": "EG"},
            "city": {"name": "Cairo"},
            "area": {"name": "Maadi"},
        },
        "workTypes": [{"id": 1, "name": "full_time"}],
        "uri": "jobs/p/abc123-ai-ml-engineer-acme-cairo-egypt",
        "postedAt": "11/30/2026 05:25:57",
        **over,
    }
    return {"type": "job", "id": ident, "attributes": attributes}


class _Site:
    """A fake Wuzzuf that records every request it receives."""

    def __init__(self, hits: list[object], details: object, *, robots: str = "") -> None:
        self.hits, self.details, self.robots = hits, details, robots
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=self.robots or "User-agent: *\nAllow: /\n")
        if request.url.path == "/api/search/job":
            return httpx.Response(200, json={"meta": {}, "data": self.hits})
        return httpx.Response(200, json={"meta": {}, "data": self.details})

    def source(self) -> WuzzufSource:
        return WuzzufSource(
            client=httpx.AsyncClient(transport=httpx.MockTransport(self)),
            rate_limit_per_host_rps=0,
        )


async def test_a_search_posts_the_keywords_then_batches_the_detail_request() -> None:
    site = _Site([_hit()], [_detail()])
    (job,) = await site.source().search(JobQuery(keywords=("machine learning",), limit=15))

    search = next(r for r in site.requests if r.url.path == "/api/search/job")
    assert search.method == "POST"
    assert search.headers["content-type"] == CONTENT_TYPE
    assert json.loads(search.content)["query"] == "machine learning"
    detail = next(r for r in site.requests if r.url.path == "/api/job")
    assert detail.url.params.get_list("filter[other][ids][]") == [ID]
    assert len([r for r in site.requests if r.url.path != "/robots.txt"]) == 2

    assert job.source == "wuzzuf"
    assert job.url == "https://wuzzuf.net/jobs/p/abc123-ai-ml-engineer-acme-cairo-egypt"
    assert job.company_raw == "Acme"
    assert job.location_raw == "Maadi, Cairo, Egypt"
    assert job.remote is True
    assert job.salary_raw == "EGP 10,000 - 60,000 / Per Month"
    assert job.currency_raw == "EGP"
    assert job.employment_type == "full_time"
    assert job.seniority_raw == "Experienced"
    assert job.tags == ("Machine Learning", "Python")
    assert "<li>Python</li>" in job.description_html
    assert job.posted_at == datetime(2026, 11, 30, 5, 25, 57, tzinfo=timezone(timedelta(hours=2)))
    assert job.raw["experimental"] is True


async def test_nothing_found_is_an_honest_empty_answer_without_a_detail_request() -> None:
    site = _Site([], [])
    assert await site.source().search(JobQuery(keywords=("zzz",))) == []
    assert not [r for r in site.requests if r.url.path == "/api/job"]


async def test_a_second_page_is_read_only_when_the_first_is_full_and_capped_at_two() -> None:
    hits = [_hit(f"id-{n}") for n in range(15)]
    site = _Site(hits, [_detail(f"id-{n}") for n in range(15)])
    await site.source().search(JobQuery(keywords=("ml",), limit=200))
    searches = [r for r in site.requests if r.url.path == "/api/search/job"]
    assert [json.loads(r.content)["startIndex"] for r in searches] == [0, 15]


async def test_a_closed_posting_is_dropped_and_the_company_stays_blank_when_hidden() -> None:
    site = _Site([_hit(company="")], [_detail(status="closed"), _detail(ident="other")])
    jobs = await site.source().search(JobQuery(keywords=("ml",)))
    assert [(j.external_id, j.company_raw) for j in jobs] == [("other", "")]


@pytest.mark.parametrize(
    ("hits", "details", "message"),
    [
        ({"unexpected": 1}, [], "search has no data list"),
        ([{"nope": 1}], [], "carry no ids"),
        ([_hit()], {"unexpected": 1}, "no data list"),
        ([_hit()], [{"type": "job", "id": ID, "attributes": {"headline": "x"}}], "no job detail"),
    ],
)
async def test_a_changed_response_shape_is_a_named_failure_not_an_empty_board(
    hits: object, details: object, message: str
) -> None:
    site = _Site(hits, details)  # type: ignore[arg-type]
    with pytest.raises(PermanentError, match=message):
        await site.source().search(JobQuery(keywords=("ml",)))


async def test_a_site_that_forbids_the_api_in_robots_is_not_called() -> None:
    site = _Site([_hit()], [_detail()], robots="User-agent: *\nDisallow: /api/\n")
    with pytest.raises(BlockedError):
        await site.source().search(JobQuery(keywords=("ml",)))
    assert [r.url.path for r in site.requests] == ["/robots.txt"]


async def test_a_challenge_page_and_an_outage_are_classified() -> None:
    blocked = WuzzufSource(
        client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(403))),
        rate_limit_per_host_rps=0,
    )
    with pytest.raises(PermanentError, match="403"):
        await blocked.search(JobQuery(keywords=("ml",)))
    down = WuzzufSource(
        client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(502))),
        rate_limit_per_host_rps=0,
    )
    with pytest.raises(TransientError):
        await down.search(JobQuery(keywords=("ml",)))


async def test_a_repeated_query_is_served_from_the_cache() -> None:
    site = _Site([_hit()], [_detail()])
    source = site.source()
    await source.search(JobQuery(keywords=("ml",)))
    await source.search(JobQuery(keywords=("ml",)))
    assert len([r for r in site.requests if r.url.path == "/api/search/job"]) == 1


async def test_get_job_finds_a_posting_by_its_url_slug() -> None:
    site = _Site([_hit()], [_detail()])
    url = "https://wuzzuf.net/jobs/p/abc123-ai-ml-engineer-acme-cairo-egypt"
    assert (await site.source().get_job(url)).external_id == ID
    with pytest.raises(PermanentError, match="not a Wuzzuf"):
        await site.source().get_job("https://wuzzuf.net/about")
    with pytest.raises(PermanentError, match="no Wuzzuf posting"):
        await site.source().get_job("https://wuzzuf.net/jobs/p/zzz-unknown-thing")


async def test_the_source_is_keyless_and_never_applies() -> None:
    source = _Site([], []).source()
    assert await source.is_configured() is True
    assert source.requires_credentials is False
    assert await source.supports_application() is False
    await source.close()
