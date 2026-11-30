"""Himalayas: the API's real shape, attribution, expiry and the eligibility gate."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from app.domain.common.errors import PermanentError
from app.domain.job.remote_eligibility import assess_remote_eligibility
from app.domain.ports import JobQuery
from app.infrastructure.sources.himalayas import ATTRIBUTION, HimalayasSource

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
FUTURE = int(datetime(2027, 1, 1, tzinfo=UTC).timestamp())
PAST = int(datetime(2026, 11, 1, tzinfo=UTC).timestamp())


def _entry(**over: object) -> dict[str, object]:
    return {
        "title": "Machine Learning Engineer",
        "companyName": "Acme",
        "employmentType": "Full Time",
        "minSalary": 90000,
        "maxSalary": 120000,
        "salaryPeriod": "annual",
        "currency": "USD",
        "seniority": ["Mid-level"],
        "locationRestrictions": [],
        "categories": ["Machine-Learning-Engineer"],
        "description": "<p>Build models.</p>",
        "pubDate": 1796001192,
        "expiryDate": FUTURE,
        "applicationLink": "https://himalayas.app/companies/acme/jobs/ml?utm_source=api",
        "guid": "https://himalayas.app/companies/acme/jobs/ml",
        **over,
    }


def _source(handler: httpx.MockTransport | None = None, payload: object = None) -> HimalayasSource:
    seen: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(200, json=payload)

    source = HimalayasSource(
        client=httpx.AsyncClient(transport=handler or httpx.MockTransport(serve)),
        rate_limit_per_host_rps=0,
        now=lambda: NOW,
    )
    source.seen = seen  # type: ignore[attr-defined]
    return source


async def test_a_keyword_query_uses_the_search_endpoint_and_maps_the_posting() -> None:
    source = _source(payload={"jobs": [_entry()]})
    jobs = await source.search(JobQuery(keywords=("machine learning", "engineer")))

    request = next(r for r in source.seen if r.url.path != "/robots.txt")  # type: ignore[attr-defined]
    assert request.url.path == "/jobs/api/search"
    assert request.url.params["q"] == "machine learning engineer"
    (job,) = jobs
    assert job.source == "himalayas"
    assert job.url == "https://himalayas.app/companies/acme/jobs/ml"
    assert job.raw["applicationLink"].startswith("https://himalayas.app/companies/acme/jobs/ml?")
    assert job.raw["attribution"] == ATTRIBUTION
    assert job.salary_raw == "USD 90,000 - 120,000 / annual"
    assert job.currency_raw == "USD"
    assert job.remote is True
    assert job.seniority_raw == "Mid-level"
    assert job.posted_at == datetime.fromtimestamp(1796001192, tz=UTC)


async def test_no_keywords_reads_the_first_browse_page() -> None:
    source = _source(payload={"jobs": [_entry()]})
    await source.search(JobQuery(keywords=()))
    request = next(r for r in source.seen if r.url.path != "/robots.txt")  # type: ignore[attr-defined]
    assert request.url.path == "/jobs/api"


async def test_an_expired_posting_is_dropped() -> None:
    source = _source(payload={"jobs": [_entry(), _entry(expiryDate=PAST, guid="https://x/old")]})
    assert [j.url for j in await source.search(JobQuery(keywords=("ml",)))] == [
        "https://himalayas.app/companies/acme/jobs/ml"
    ]


async def test_the_same_query_is_served_from_the_cache() -> None:
    source = _source(payload={"jobs": [_entry()]})
    await source.search(JobQuery(keywords=("ml",)))
    await source.search(JobQuery(keywords=("ml",)))
    searches = [r for r in source.seen if r.url.path == "/jobs/api/search"]  # type: ignore[attr-defined]
    assert len(searches) == 1


async def test_a_changed_payload_is_a_loud_error_not_an_empty_board() -> None:
    with pytest.raises(PermanentError, match="no jobs list"):
        await _source(payload={"results": []}).search(JobQuery(keywords=("ml",)))
    with pytest.raises(PermanentError, match="no posting could be read"):
        await _source(payload={"jobs": [{"name": "?"}]}).search(JobQuery(keywords=("ml",)))


async def test_a_listed_country_restriction_decides_the_eligibility_gate() -> None:
    open_world = _source(payload={"jobs": [_entry()]})
    egypt = _source(payload={"jobs": [_entry(locationRestrictions=["France", "Egypt"])]})
    us_only = _source(payload={"jobs": [_entry(locationRestrictions=["United States"])]})

    def status(source: HimalayasSource, jobs: list) -> str:  # type: ignore[type-arg]
        return assess_remote_eligibility(
            jobs[0].description_html,
            candidate_country="EG",
            posting_url=jobs[0].url,
            observed_at=NOW,
            source_name="himalayas",
            verified=True,
        ).status.value

    query = JobQuery(keywords=("ml",))
    assert status(open_world, await open_world.search(query)) == "ELIGIBLE"
    assert status(egypt, await egypt.search(query)) == "ELIGIBLE"
    assert status(us_only, await us_only.search(query)) == "INELIGIBLE"


async def test_get_job_uses_the_single_job_endpoint_and_a_closed_job_is_an_error() -> None:
    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/jobs/api/companies/acme/jobs/ml":
            return httpx.Response(200, json={"job": _entry()})
        return httpx.Response(410, json={"expiryDate": PAST})

    source = _source(httpx.MockTransport(serve))
    job = await source.get_job("https://himalayas.app/companies/acme/jobs/ml")
    assert job.title == "Machine Learning Engineer"
    with pytest.raises(PermanentError):
        await source.get_job("https://himalayas.app/companies/acme/jobs/gone")
    with pytest.raises(PermanentError, match="not a Himalayas"):
        await source.get_job("https://elsewhere.test/jobs/x")


async def test_the_source_is_keyless_and_never_applies() -> None:
    source = _source(payload={"jobs": []})
    assert await source.is_configured() is True
    assert source.requires_credentials is False
    assert await source.supports_application() is False
    assert await source.search(JobQuery(keywords=("ml",))) == []
    await source.close()
