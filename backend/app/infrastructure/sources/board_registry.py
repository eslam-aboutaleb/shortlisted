"""The discovered boards: find them, check them, keep the best in a file.

`scan_boards` asks the Common Crawl URL index (free, no key) which companies
have a board on each ATS, reads every board once through the same adapters the
search uses, scores them, and keeps the best. The search then reads those
boards in addition to the ones an operator configured.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

import httpx

from app.application.job.board_scan import (
    ATS_HOSTS,
    NO_CHOICES,
    BoardFit,
    BoardScore,
    best_boards,
    score_board,
    slugs_from_urls,
)
from app.domain.ports import JobQuery, RawJob
from app.infrastructure.sources.ashby import AshbySource
from app.infrastructure.sources.greenhouse import GreenhouseSource
from app.infrastructure.sources.lever import LeverSource
from app.infrastructure.sources.small_boards import SMALL_BOARD_SOURCES
from app.infrastructure.sources.workable import WorkableSource

CDX_URL = "https://index.commoncrawl.org/{crawl}-index"
DEFAULT_CRAWL = "CC-MAIN-2026-47"
#: Older crawls fill in boards the newest crawl did not reach.
FALLBACK_CRAWLS = ("CC-MAIN-2026-43", "CC-MAIN-2026-39")

#: A fetcher reads one board and returns its postings.
BoardFetcher = Callable[[str, str], Awaitable[Sequence[RawJob]]]


class _Searchable(Protocol):
    """A source the registry reads one board through."""

    async def search(self, query: JobQuery) -> list[RawJob]: ...


def load_boards(path: str) -> dict[str, list[str]]:
    """The saved boards by ATS; a missing or damaged file means none."""
    if not path:
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    boards = data.get("boards") if isinstance(data, dict) else None
    if not isinstance(boards, dict):
        return {}
    return {
        str(ats): [str(slug) for slug in slugs if isinstance(slug, str) and slug]
        for ats, slugs in boards.items()
        if isinstance(slugs, list)
    }


def save_boards(path: str, scores: Sequence[BoardScore], *, now: datetime | None = None) -> None:
    boards: dict[str, list[str]] = {}
    for score in scores:
        boards.setdefault(score.ats, []).append(score.slug)
    detail = [
        {"ats": s.ats, "slug": s.slug, "open_roles": s.open_roles, "suitable": s.suitable}
        for s in scores
    ]
    payload = {
        "scanned_at": (now or datetime.now(UTC)).isoformat(),
        "boards": boards,
        "detail": detail,
    }
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=1), encoding="utf-8")
    temporary.replace(target)


PREFIXES = "abcdefghijklmnopqrstuvwxyz0123456789"


# The index throttles bursts, so requests are spaced out.
CDX_PAUSE_SECONDS = 0.5
CDX_ATTEMPTS = 3


async def find_slugs(
    client: httpx.AsyncClient,
    ats: str,
    *,
    crawls: tuple[str, ...] = (DEFAULT_CRAWL, FALLBACK_CRAWLS[0]),
    prefixes: str = PREFIXES,
    limit: int = 1500,
) -> list[str]:
    """Company slugs on one ATS from the Common Crawl URL index.

    The index returns urls in alphabetical order and caps each answer, so one
    query per first letter is asked, newest crawl first, then older ones.
    """
    gate = asyncio.Semaphore(2)
    urls: list[str] = []

    async def ask(name: str, host: str, prefix: str) -> None:
        response: httpx.Response | None = None
        async with gate:
            for _attempt in range(CDX_ATTEMPTS):
                try:
                    response = await client.get(
                        CDX_URL.format(crawl=name),
                        params={
                            "url": f"{host}/{prefix}*",
                            "output": "json",
                            "fl": "url",
                            "limit": str(limit),
                        },
                    )
                except httpx.HTTPError:
                    response = None
                await asyncio.sleep(CDX_PAUSE_SECONDS)
                if response is not None and response.status_code < 500:
                    break
        if response is None or response.status_code != 200:
            return
        for line in response.text.splitlines():
            try:
                urls.append(str(json.loads(line)["url"]))
            except (ValueError, KeyError, TypeError):
                continue

    await asyncio.gather(
        *(
            ask(name, host, prefix)
            for name in crawls
            for host in ATS_HOSTS[ats]
            for prefix in prefixes
        )
    )
    return slugs_from_urls(ats, urls)


def adapter_fetcher(client: httpx.AsyncClient) -> BoardFetcher:
    """Read a board through the adapter the search itself uses."""

    async def fetch(ats: str, slug: str) -> Sequence[RawJob]:
        source: _Searchable
        if ats == "ashby":
            source = AshbySource(slug, client=client, company=slug, rate_limit_per_host_rps=5)
        elif ats == "greenhouse":
            source = GreenhouseSource(slug, company=slug, client=client, rate_limit_per_host_rps=5)
        elif ats == "lever":
            source = LeverSource(slug, client=client, rate_limit_per_host_rps=5)
        elif ats in SMALL_BOARD_SOURCES:
            source = SMALL_BOARD_SOURCES[ats](slug, client=client)
        else:
            source = WorkableSource(slug, client=client, rate_limit_per_host_rps=5)
        return await source.search(JobQuery(keywords=("engineer",), limit=100))

    return fetch


async def scan_boards(
    slugs_by_ats: dict[str, list[str]],
    fetch: BoardFetcher,
    *,
    keep: int = 40,
    concurrency: int = 12,
    per_ats_limit: int = 2000,
    fit: BoardFit = NO_CHOICES,
) -> tuple[list[BoardScore], int]:
    """Score every candidate board; return the best and how many were read."""
    gate = asyncio.Semaphore(concurrency)
    scores: list[BoardScore] = []
    read = 0

    async def one(ats: str, slug: str) -> None:
        nonlocal read
        async with gate:
            try:
                jobs = await fetch(ats, slug)
            except Exception:
                return
        read += 1
        scores.append(score_board(ats, slug, jobs, fit))

    await asyncio.gather(
        *(one(ats, slug) for ats, slugs in slugs_by_ats.items() for slug in slugs[:per_ats_limit])
    )
    return best_boards(scores, keep=keep), read
