"""We Work Remotely: the RSS feed's real shape, the region statement and failure modes."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from app.domain.common.errors import PermanentError
from app.domain.job.remote_eligibility import assess_remote_eligibility
from app.domain.ports import JobQuery
from app.infrastructure.sources.weworkremotely import ATTRIBUTION, WeWorkRemotelySource

pytestmark = pytest.mark.unit


def _item(title: str, region: str, slug: str) -> str:
    return f"""<item>
      <title>{title}</title>
      <region>{region}</region><country></country><state></state>
      <skills>Python, Machine Learning</skills>
      <category>Back-End Programming</category>
      <type>Full-Time</type>
      <description>&lt;p&gt;Build &amp;amp; ship.&lt;/p&gt;</description>
      <pubDate>Sun, 29 Nov 2026 21:08:27 +0000</pubDate>
      <expires_at>Tue, 29 Dec 2026 21:08:26 +0000</expires_at>
      <guid>https://weworkremotely.com/remote-jobs/{slug}</guid>
      <link>https://weworkremotely.com/remote-jobs/{slug}</link>
    </item>"""


def _feed(*items: str) -> str:
    body = "".join(items)
    return f"""<?xml version="1.0"?><rss version="2.0"><channel><title>WWR</title>
    <ttl>60</ttl>{body}</channel></rss>"""


def _source(body: str, status: int = 200) -> WeWorkRemotelySource:
    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(status, text=body)

    return WeWorkRemotelySource(
        client=httpx.AsyncClient(transport=httpx.MockTransport(serve)),
        rate_limit_per_host_rps=0,
    )


async def test_items_map_onto_raw_jobs_with_the_company_split_from_the_title() -> None:
    source = _source(_feed(_item("Acme: ML Engineer", "Anywhere in the World", "acme-ml")))
    (job,) = await source.search(JobQuery(keywords=()))
    assert (job.company_raw, job.title) == ("Acme", "ML Engineer")
    assert job.url == "https://weworkremotely.com/remote-jobs/acme-ml"
    assert job.location_raw == "Anywhere in the World"
    assert job.employment_type == "Full-Time"
    assert job.tags == ("Python", "Machine Learning")
    assert job.posted_at == datetime(2026, 11, 29, 21, 8, 27, tzinfo=UTC)
    assert job.raw["attribution"] == ATTRIBUTION
    assert job.remote is True


async def test_a_title_without_a_company_prefix_keeps_the_whole_title() -> None:
    (job,) = await _source(_feed(_item("Machine Learning Engineer", "USA Only", "x"))).search(
        JobQuery(keywords=())
    )
    assert (job.company_raw, job.title) == ("", "Machine Learning Engineer")


async def test_the_region_restriction_reaches_the_eligibility_gate() -> None:
    source = _source(
        _feed(
            _item("A: One", "USA Only", "one"),
            _item("B: Two", "Anywhere in the World", "two"),
        )
    )
    jobs = await source.search(JobQuery(keywords=()))
    verdict = {
        j.title: assess_remote_eligibility(
            j.description_html,
            candidate_country="EG",
            posting_url=j.url,
            observed_at=datetime(2026, 11, 30, tzinfo=UTC),
            source_name="weworkremotely",
            verified=True,
        ).status.value
        for j in jobs
    }
    assert verdict == {"One": "INELIGIBLE", "Two": "ELIGIBLE"}


async def test_the_feed_is_fetched_once_and_get_job_reads_it() -> None:
    source = _source(_feed(_item("Acme: ML Engineer", "USA Only", "acme-ml")))
    job = await source.get_job("https://weworkremotely.com/remote-jobs/acme-ml/")
    assert job.title == "ML Engineer"
    with pytest.raises(PermanentError, match="no We Work Remotely posting"):
        await source.get_job("https://weworkremotely.com/remote-jobs/missing")


@pytest.mark.parametrize("body", ["<html>blocked</html>", _feed("<item><title></title></item>")])
async def test_a_changed_or_blocked_feed_is_a_loud_error(body: str) -> None:
    with pytest.raises(PermanentError):
        await _source(body).search(JobQuery(keywords=()))


async def test_an_empty_feed_is_an_honest_empty_answer() -> None:
    assert await _source(_feed()).search(JobQuery(keywords=())) == []


async def test_an_oversized_feed_is_refused() -> None:
    with pytest.raises(PermanentError, match="larger than expected"):
        await _source("x" * (8 * 1024 * 1024 + 1)).search(JobQuery(keywords=()))


async def test_the_source_is_keyless_and_never_applies() -> None:
    source = _source(_feed())
    assert await source.is_configured() is True
    assert source.requires_credentials is False
    assert await source.supports_application() is False
    await source.close()
