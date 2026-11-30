"""Live proof for the new job sources: real network, nothing replaced.

Opt in with `SHORTLISTED_LIVE_SOURCES=1`; without it every test skips, so CI
never depends on third-party uptime. Each source is asked one narrow question
through its real adapter, including the real JobSpy Bayt scraper and Wuzzuf's
real endpoints. Volume is a handful of requests per source, paced by the
adapters themselves.
"""

from __future__ import annotations

import os

import pytest

from app.domain.ports import JobQuery, JobSource, RawJob
from app.infrastructure.sources.bayt import BaytSource
from app.infrastructure.sources.himalayas import HimalayasSource
from app.infrastructure.sources.weworkremotely import WeWorkRemotelySource
from app.infrastructure.sources.wuzzuf import WuzzufSource

pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(
        os.environ.get("SHORTLISTED_LIVE_SOURCES") != "1",
        reason="live source checks are opt-in: set SHORTLISTED_LIVE_SOURCES=1",
    ),
]

QUERY = JobQuery(keywords=("machine learning engineer",), limit=30)


def _well_formed(jobs: list[RawJob], source: str) -> None:
    assert jobs, f"{source} returned nothing for a broad query"
    for job in jobs:
        assert job.source == source
        assert job.title.strip() and job.url.startswith("https://")
        assert "<" not in job.title and "&amp;" not in job.title
    assert any(job.company_raw.strip() for job in jobs)


@pytest.mark.parametrize(
    ("source", "name"),
    [
        (HimalayasSource(), "himalayas"),
        (WeWorkRemotelySource(), "weworkremotely"),
        (WuzzufSource(), "wuzzuf"),
        (BaytSource(), "bayt"),
    ],
)
async def test_the_real_source_answers_with_well_formed_postings(
    source: JobSource, name: str
) -> None:
    try:
        _well_formed(await source.search(QUERY), name)
    finally:
        await source.close()  # type: ignore[attr-defined]


async def test_wuzzuf_returns_egyptian_postings() -> None:
    source = WuzzufSource()
    try:
        jobs = await source.search(QUERY)
    finally:
        await source.close()
    assert any("egypt" in (job.location_raw or "").lower() for job in jobs)
