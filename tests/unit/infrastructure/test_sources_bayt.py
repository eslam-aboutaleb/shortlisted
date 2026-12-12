"""Bayt via JobSpy: only the Bayt scraper is asked for, and breaks are classified.

The scraper itself is exercised live (see test_sources_live.py); here the
library call is replaced by a function returning the library's real table
shape, so the mapping and the degrade paths are checked deterministically.
"""

from __future__ import annotations

from datetime import date

import httpx
import pandas as pd
import pytest

from app.domain.common.errors import BlockedError, PermanentError, TransientError
from app.domain.ports import JobQuery
from app.infrastructure.sources import bayt as bayt_module
from app.infrastructure.sources.bayt import BaytSource
from app.infrastructure.sources.polite import PoliteClient

pytestmark = pytest.mark.unit


def _frame(*rows: dict[str, object]) -> pd.DataFrame:
    return pd.DataFrame(list(rows))


def _row(**over: object) -> dict[str, object]:
    return {
        "id": "bayt-1",
        "site": "bayt",
        "job_url": "https://www.bayt.com/en/egypt/jobs/ai-engineer-1/",
        "title": "AI Engineer",
        "company": "Acme",
        "location": "Cairo, Egypt",
        "date_posted": date(2026, 11, 27),
        "job_type": None,
        "min_amount": float("nan"),
        "max_amount": None,
        "currency": None,
        "is_remote": True,
        "description": None,
        "job_level": None,
        **over,
    }


class _Scrape:
    def __init__(self, result: object) -> None:
        self.result, self.calls = result, []

    def __call__(self, **kwargs: object) -> object:
        self.calls.append(kwargs)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _page_source(page: str, *, status: int = 200) -> BaytSource:
    """A source whose posting page answers with `page`."""

    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("robots.txt"):
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(status, text=page)

    http = PoliteClient(
        label="Bayt", client=httpx.AsyncClient(transport=httpx.MockTransport(serve))
    )
    return BaytSource(scrape=_Scrape(_frame()), http=http)


_POSTING_PAGE = """
<html><head><script type="application/ld+json">
{"@context": "https://schema.org", "@type": "JobPosting",
 "title": "AI Engineer",
 "description": "<p>Build models. Kubernetes and Python.</p>",
 "datePosted": "2026-11-26",
 "employmentType": "FULL_TIME",
 "jobLocationType": "TELECOMMUTE",
 "hiringOrganization": {"@type": "Organization", "name": "Acme"},
 "jobLocation": {"@type": "Place", "address": {"@type": "PostalAddress",
   "addressLocality": "Cairo", "addressRegion": "Cairo", "addressCountry": "EG"}}}
</script></head><body></body></html>
"""


async def test_detail_identity_decodes_html_entities_like_search_results() -> None:
    page = _POSTING_PAGE.replace("AI Engineer", "AI &amp; ML Engineer").replace(
        '"name": "Acme"', '"name": "Acme &amp; Co"'
    )
    source = _page_source(page)
    try:
        job = await source.get_job("https://www.bayt.com/en/egypt/jobs/ai-engineer-123/")
        assert job.title == "AI & ML Engineer"
        assert job.company_raw == "Acme & Co"
    finally:
        await source.close()


def _source(scrape: _Scrape, robots: str = "") -> BaytSource:
    def serve(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=robots or "User-agent: *\nAllow: /\n")

    http = PoliteClient(
        label="Bayt", client=httpx.AsyncClient(transport=httpx.MockTransport(serve))
    )
    return BaytSource(scrape=scrape, http=http)


async def test_only_the_bayt_scraper_is_ever_requested_and_the_posting_is_mapped() -> None:
    scrape = _Scrape(_frame(_row(min_amount=1000.0, max_amount=2000.0, currency="EGP")))
    (job,) = await _source(scrape).search(JobQuery(keywords=("machine learning", "engineer")))

    (call,) = scrape.calls
    assert call["site_name"] == ["bayt"]
    assert call["search_term"] == "machine learning engineer"
    assert call["location"] is None
    assert call["verbose"] == 0
    assert job.source == "bayt"
    assert job.company_raw == "Acme"
    assert job.location_raw == "Cairo, Egypt"
    assert job.remote is True
    assert job.salary_raw == "EGP 1,000 - 2,000"
    assert job.posted_at is not None and job.posted_at.date() == date(2026, 11, 27)
    assert job.description_html == ""
    assert job.raw == {"experimental": True, "via": "jobspy"}


async def test_missing_values_in_the_table_become_blanks_not_the_word_nan() -> None:
    (job,) = await _source(_Scrape(_frame(_row(company=float("nan"))))).search(
        JobQuery(keywords=())
    )
    assert job.company_raw == ""


async def test_the_same_query_is_scraped_once() -> None:
    scrape = _Scrape(_frame(_row()))
    source = _source(scrape)
    await source.search(JobQuery(keywords=("ml",)))
    await source.search(JobQuery(keywords=("ml",)))
    assert len(scrape.calls) == 1


async def test_nothing_found_is_an_honest_empty_answer() -> None:
    assert await _source(_Scrape(_frame())).search(JobQuery(keywords=("ml",))) == []


async def test_a_scrape_that_raises_is_a_transient_classified_failure() -> None:
    with pytest.raises(TransientError, match="Bayt scrape failed: RuntimeError"):
        await _source(_Scrape(RuntimeError("blocked"))).search(JobQuery(keywords=("ml",)))


async def test_rows_that_cannot_be_read_are_a_permanent_named_failure() -> None:
    with pytest.raises(PermanentError, match="no posting could be read"):
        await _source(_Scrape(_frame({"unexpected": 1}))).search(JobQuery(keywords=("ml",)))
    with pytest.raises(PermanentError, match="something other than a table"):
        await _source(_Scrape("<html>")).search(JobQuery(keywords=("ml",)))


async def test_a_path_robots_forbids_is_never_scraped() -> None:
    scrape = _Scrape(_frame(_row()))
    source = _source(scrape, robots="User-agent: *\nDisallow: /en/egypt/jobs/\n")
    with pytest.raises(BlockedError):
        await source.search(JobQuery(keywords=("ml",)))
    assert scrape.calls == []


async def test_a_missing_library_is_a_clear_status_not_an_import_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import builtins

    real = builtins.__import__

    def refuse(name: str, *args: object, **kwargs: object) -> object:
        if name == "jobspy":
            raise ModuleNotFoundError("jobspy")
        return real(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", refuse)
    with pytest.raises(PermanentError, match="JobSpy library is not usable"):
        bayt_module._jobspy_scrape()


def test_the_real_library_resolves_and_exposes_the_scrape_entry_point() -> None:
    assert callable(bayt_module._jobspy_scrape())


async def test_get_job_matches_by_url_and_the_source_is_keyless() -> None:
    source = _page_source(_POSTING_PAGE)
    job = await source.get_job("https://www.bayt.com/en/egypt/jobs/ai-engineer-1")
    assert job.external_id == "bayt-1"
    assert job.title == "AI Engineer"
    assert job.company_raw == "Acme"
    assert "Kubernetes" in job.description_html
    assert job.location_raw == "Cairo, Egypt"
    assert job.posted_at is not None and job.posted_at.date() == date(2026, 11, 26)
    assert job.employment_type == "FULL_TIME"
    assert job.remote is True
    assert job.raw == {"experimental": True, "via": "ld+json"}
    assert await source.is_configured() is True
    assert source.requires_credentials is False
    assert await source.supports_application() is False
    await source.close()


async def test_a_posting_that_is_gone_is_a_permanent_named_failure() -> None:
    with pytest.raises(PermanentError) as gone:
        await _page_source("", status=404).get_job(
            "https://www.bayt.com/en/egypt/jobs/ai-engineer-1"
        )
    assert gone.value.details["status"] == 404


async def test_a_page_without_a_posting_is_a_permanent_named_failure() -> None:
    with pytest.raises(PermanentError, match="no Bayt posting"):
        await _page_source("<html><body>nothing here</body></html>").get_job(
            "https://www.bayt.com/en/egypt/jobs/ai-engineer-1"
        )


async def test_the_place_searched_is_only_the_one_the_user_chose() -> None:
    scrape = _Scrape(_frame(_row()))
    source = _source(scrape)

    await source.search(JobQuery(keywords=("python",), location="Dubai"))
    await source.search(JobQuery(keywords=("python",), locations=("Egypt",)))

    assert [c["location"] for c in scrape.calls] == ["Dubai", "Egypt"]
