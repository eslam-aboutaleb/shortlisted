from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from app.application.job.board_scan import BoardFit, BoardScore
from app.domain.ports import RawJob
from app.infrastructure.sources.board_registry import (
    find_slugs,
    load_boards,
    save_boards,
    scan_boards,
)

pytestmark = pytest.mark.unit


def raw(title: str, location: str = "Remote") -> RawJob:
    return RawJob(
        source="ashby",
        external_id=title,
        url="https://x/" + title,
        title=title,
        description_html="",
        company_raw="Acme",
        location_raw=location,
        remote=True,
    )


def test_saved_boards_load_back_by_ats(tmp_path: Path) -> None:
    path = str(tmp_path / "sub" / "boards.json")
    scores = [BoardScore("ashby", "a", 5, 2), BoardScore("lever", "b", 3, 1)]

    save_boards(path, scores, now=datetime(2026, 11, 29, tzinfo=UTC))

    assert load_boards(path) == {"ashby": ["a"], "lever": ["b"]}
    assert json.loads(Path(path).read_text())["scanned_at"].startswith("2026-11-29")


def test_a_missing_or_damaged_file_means_no_boards(tmp_path: Path) -> None:
    broken = tmp_path / "broken.json"
    broken.write_text("{not json")

    assert load_boards("") == {}
    assert load_boards(str(tmp_path / "absent.json")) == {}
    assert load_boards(str(broken)) == {}


async def test_slugs_are_read_from_the_crawl_index_across_crawls(monkeypatch) -> None:
    monkeypatch.setattr("app.infrastructure.sources.board_registry.CDX_PAUSE_SECONDS", 0)
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url.path))
        crawl = request.url.path
        slug = "newco" if "2026-47" in crawl else "oldco"
        line = json.dumps({"url": f"https://jobs.ashbyhq.com/{slug}/job1"})
        return httpx.Response(200, text=line + "\nnot json\n")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        slugs = await find_slugs(client, "ashby")

    assert slugs == ["newco", "oldco"]
    assert len(seen) == 72


async def test_an_unreachable_index_gives_no_slugs(monkeypatch) -> None:
    monkeypatch.setattr("app.infrastructure.sources.board_registry.CDX_PAUSE_SECONDS", 0)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await find_slugs(client, "ashby") == []


async def test_a_scan_keeps_the_best_boards_and_skips_dead_ones() -> None:
    boards = {
        "good": [raw("Python Engineer"), raw("AI Engineer")],
        "weak": [raw("Python Engineer")],
        "sales": [raw("Account Executive")],
    }

    async def fetch(ats: str, slug: str) -> list[RawJob]:
        if slug == "dead":
            raise ConnectionError("404")
        return boards[slug]

    kept, read = await scan_boards(
        {"ashby": ["good", "weak", "sales", "dead"]},
        fetch,
        keep=2,
        concurrency=2,
        fit=BoardFit(roles=("python", "ai engineer")),
    )

    assert [s.slug for s in kept] == ["good", "weak"]
    assert read == 3
