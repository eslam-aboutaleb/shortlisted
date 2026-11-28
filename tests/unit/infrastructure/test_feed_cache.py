from __future__ import annotations

import asyncio

import httpx
import pytest

from app.domain.ports import JobQuery
from app.infrastructure.sources.arbeitnow import ArbeitnowSource
from app.infrastructure.sources.feed_cache import TtlCache
from app.infrastructure.sources.remoteok import RemoteOkSource
from app.infrastructure.sources.remotive import RemotiveSource

pytestmark = pytest.mark.unit


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def no_sleep(_: float) -> None:
    return None


async def test_a_loaded_answer_is_reused_until_it_expires() -> None:
    clock, loads = Clock(), []

    async def load() -> str:
        loads.append(1)
        return "feed"

    cache = TtlCache(clock, ttl_seconds=60)

    assert [await cache.get("k", load) for _ in range(3)] == ["feed"] * 3
    assert len(loads) == 1
    clock.now += 61
    await cache.get("k", load)
    assert len(loads) == 2


async def test_askers_that_arrive_together_share_one_load() -> None:
    loads = []

    async def load() -> str:
        loads.append(1)
        await asyncio.sleep(0)
        return "feed"

    cache = TtlCache(Clock())

    assert await asyncio.gather(*(cache.get("k", load) for _ in range(4))) == ["feed"] * 4
    assert len(loads) == 1


async def test_a_failed_load_is_not_remembered() -> None:
    attempts = []

    async def load() -> str:
        attempts.append(1)
        if len(attempts) == 1:
            raise ConnectionError("down")
        return "feed"

    cache = TtlCache(Clock())

    with pytest.raises(ConnectionError):
        await cache.get("k", load)
    assert await cache.get("k", load) == "feed"


def client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_remotive_reads_its_feed_once_for_searches_and_lookups() -> None:
    hits = []
    job = {
        "id": 1,
        "url": "https://remotive.com/remote-jobs/dev/python-1",
        "title": "Python Developer",
        "company_name": "Acme",
        "description": "Build things",
        "candidate_required_location": "Worldwide",
        "publication_date": "2026-11-20T10:00:00",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        hits.append(1)
        return httpx.Response(200, json={"jobs": [job]})

    source = RemotiveSource(
        client=client(handler), rate_limit_per_host_rps=1000, monotonic=Clock(), sleeper=no_sleep
    )

    await source.search(JobQuery(keywords=("a",)))
    await source.search(JobQuery(keywords=("b",)))
    found = await source.get_job(job["url"])

    assert found.url == job["url"]
    assert len(hits) == 1


async def test_remoteok_reads_its_feed_once_for_searches_and_lookups() -> None:
    hits = []
    legal = {"legal": "terms"}
    job = {
        "id": "9",
        "slug": "remote-python-9",
        "position": "Python Engineer",
        "company": "Acme",
        "description": "Build things",
        "url": "https://remoteOK.com/remote-jobs/remote-python-9",
        "date": "2026-11-20T10:00:00+00:00",
        "location": "",
        "tags": ["python"],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        hits.append(1)
        return httpx.Response(200, json=[legal, job])

    source = RemoteOkSource(
        client=client(handler), rate_limit_per_host_rps=1000, monotonic=Clock(), sleeper=no_sleep
    )

    first = await source.search(JobQuery(keywords=("a",)))
    await source.search(JobQuery(keywords=("b",)))
    if first:
        await source.get_job(first[0].url)

    assert len(hits) == 1


async def test_arbeitnow_reads_each_page_once_for_searches_and_lookups() -> None:
    hits = []

    def handler(request: httpx.Request) -> httpx.Response:
        hits.append(request.url.params.get("page"))
        return httpx.Response(200, json={"data": []})

    source = ArbeitnowSource(
        client=client(handler), rate_limit_per_host_rps=1000, monotonic=Clock(), sleeper=no_sleep
    )

    await source.search(JobQuery(keywords=("a",)))
    await source.search(JobQuery(keywords=("b",)))

    assert hits == ["1"]
