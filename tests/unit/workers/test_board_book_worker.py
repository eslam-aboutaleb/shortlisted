"""The board-book worker harvests links from fetched text and persists the book."""

from __future__ import annotations

import json

import httpx
import pytest

from app.application.job.board_book import BoardEntry, BoardState
from app.workers.board_book import (
    book_path,
    harvest,
    load_book,
    save_book,
    write_boards,
)

pytestmark = pytest.mark.unit


async def test_harvest_reads_links_from_ok_pages_and_ignores_failures() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/feed":
            return httpx.Response(
                200, text="see https://jobs.lever.co/acme/1 and https://x.breezy.hr/p/2"
            )
        if request.url.path == "/boom":
            raise httpx.ConnectError("down")
        return httpx.Response(404, text="https://jobs.ashbyhq.com/never")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        found = await harvest(
            client, ["https://h.example/feed", "https://h.example/boom", "https://h.example/gone"]
        )
    assert found == [("lever", "acme"), ("breezy", "x")]


def test_the_book_survives_a_round_trip_and_a_damaged_file_is_empty(tmp_path) -> None:
    path = book_path(str(tmp_path / "boards.json"))
    assert path.name == "boards.book.json"
    assert load_book(path) == {}
    book = {("ashby", "a"): BoardEntry("ashby", "a", BoardState.ACTIVE, 0, 5, 2, "t")}
    save_book(path, book)
    assert load_book(path) == book
    path.write_text("{not json")
    assert load_book(path) == {}


def test_the_search_file_lists_boards_by_platform(tmp_path) -> None:
    target = tmp_path / "sub" / "boards.json"
    write_boards(target, {"ashby": ["a"]})
    assert json.loads(target.read_text()) == {"boards": {"ashby": ["a"]}}
