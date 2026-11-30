"""Grow and check the book of career boards: `python -m app.workers.board_book [url ...]`.

Each URL given is fetched as plain text (a public feed, a listing page, any
list); the career-board links found in it become candidates. Then up to 60
boards are read, one at a time with a short pause, and the book is saved next
to the discovered-boards file. The boards with roles that suit a remote
candidate are written to the discovered-boards file the search reads.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import httpx

from app.application.job.board_book import (
    CHECKS_PER_RUN,
    Book,
    add_candidates,
    boards_to_search,
    check,
    from_json,
    links_in,
    to_json,
)
from app.application.job.board_scan import NO_CHOICES, BoardFit, fit_from_args
from app.config.settings import get_settings
from app.infrastructure.sources.board_registry import adapter_fetcher, load_boards
from app.infrastructure.sources.client import build_source_client

PAUSE_SECONDS = 0.5
MAX_TEXT_BYTES = 30 * 1024 * 1024


def book_path(discovered: str) -> Path:
    return Path(discovered).with_suffix(".book.json")


def load_book(path: Path) -> Book:
    try:
        return from_json(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return {}


def save_book(path: Path, book: Book) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(to_json(book), indent=1), encoding="utf-8")
    temporary.replace(path)


def write_boards(target: Path, boards: dict[str, list[str]]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"boards": boards}, indent=1), encoding="utf-8")


async def harvest(client: httpx.AsyncClient, urls: list[str]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for url in urls:
        try:
            response = await client.get(url)
        except httpx.HTTPError:
            continue
        if response.status_code == 200 and len(response.content) <= MAX_TEXT_BYTES:
            found.extend(links_in(response.text))
    return found


async def run(
    discovered: str,
    urls: list[str],
    *,
    limit: int = CHECKS_PER_RUN,
    fit: BoardFit = NO_CHOICES,
) -> dict[str, int]:
    path = book_path(discovered)
    book = load_book(path)
    # Boards already named in the discovered file start as candidates too.
    add_candidates(book, [(a, s) for a, slugs in load_boards(discovered).items() for s in slugs])
    async with build_source_client(timeout=30) as client:
        added = add_candidates(book, await harvest(client, urls))
        counts = await check(
            book,
            adapter_fetcher(client),
            limit=limit,
            pause=lambda: asyncio.sleep(PAUSE_SECONDS),
            fit=fit,
        )
    save_book(path, book)
    chosen = boards_to_search(book)
    write_boards(Path(discovered), chosen)
    return {
        **counts,
        "new_candidates": added,
        "book_size": len(book),
        "boards_with_suitable_roles": sum(len(v) for v in chosen.values()),
    }


def main() -> int:
    discovered = get_settings().sources.discovered_boards_file
    if not discovered:
        sys.stderr.write("Set APP_SOURCES__DISCOVERED_BOARDS_FILE to a writable path.\n")
        return 2
    fit, urls = fit_from_args(sys.argv[1:])
    sys.stdout.write(f"{asyncio.run(run(discovered, urls, fit=fit))}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
