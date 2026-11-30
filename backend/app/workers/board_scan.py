"""Scan for job boards and save the best: `python -m app.workers.board_scan`.

Reads company slugs from the Common Crawl URL index (free, no key), reads each
board once, keeps the boards with the most roles that suit a remote candidate,
and writes them to the file named by `APP_SOURCES__DISCOVERED_BOARDS_FILE`.
Nothing is applied to and no account is used.
"""

from __future__ import annotations

import asyncio
import sys

from app.application.job.board_scan import NO_CHOICES, BoardFit, fit_from_args
from app.config.settings import get_settings
from app.infrastructure.sources.board_registry import (
    DEFAULT_CRAWL,
    FALLBACK_CRAWLS,
    PREFIXES,
    adapter_fetcher,
    find_slugs,
    save_boards,
    scan_boards,
)
from app.infrastructure.sources.client import build_source_client

ATS_NAMES = ("ashby", "greenhouse", "lever", "workable")


async def run(
    path: str,
    *,
    crawls: tuple[str, ...] = (DEFAULT_CRAWL, FALLBACK_CRAWLS[0]),
    prefixes: str = PREFIXES,
    keep: int = 40,
    fit: BoardFit = NO_CHOICES,
) -> dict[str, int]:
    async with build_source_client(timeout=30) as client:
        candidates = {
            ats: await find_slugs(client, ats, crawls=crawls, prefixes=prefixes)
            for ats in ATS_NAMES
        }
        best, read = await scan_boards(candidates, adapter_fetcher(client), keep=keep, fit=fit)
    save_boards(path, best)
    return {
        "candidates": sum(len(v) for v in candidates.values()),
        "boards_read": read,
        "boards_kept": len(best),
    }


def main() -> int:
    path = get_settings().sources.discovered_boards_file
    if not path:
        sys.stderr.write("Set APP_SOURCES__DISCOVERED_BOARDS_FILE to a writable path.\n")
        return 2
    fit, rest = fit_from_args(sys.argv[1:])
    prefixes = rest[0] if rest else PREFIXES
    sys.stdout.write(f"{asyncio.run(run(path, prefixes=prefixes, fit=fit))}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
