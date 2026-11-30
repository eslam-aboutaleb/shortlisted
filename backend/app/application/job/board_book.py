"""The book of career boards: which ones exist, which work, which to read next.

A board is one company's public feed on one platform. The book keeps each
board's state across runs so the search reads boards that work and a scan never
asks the same dead board forever:

    candidate --first good read--> active --3 failed reads in a row--> dead

New candidates come from links found in text the system already reads (posting
pages, feeds, any public list). Each run checks a bounded number of boards, and
a platform that answers "too many requests" three times in a row is left alone
for the rest of the run, with no failure counted against its boards.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from urllib.parse import unquote

from app.application.job.board_scan import NO_CHOICES, BoardFit, score_board
from app.domain.common.errors import TransientError
from app.domain.ports import RawJob

DEAD_AFTER_FAILURES = 3
THROTTLE_STOP = 3
CHECKS_PER_RUN = 60

#: Platform -> (link pattern with the slug in group 1, whether the slug keeps its case).
_LINKS: dict[str, tuple[re.Pattern[str], bool]] = {
    "ashby": (re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9._-]{1,63})"), False),
    "greenhouse": (
        re.compile(r"(?:job-boards|boards)(?:\.eu)?\.greenhouse\.io/([A-Za-z0-9._-]{1,63})"),
        False,
    ),
    "lever": (re.compile(r"jobs\.lever\.co/([A-Za-z0-9._-]{1,63})"), False),
    "workable": (re.compile(r"apply\.workable\.com/([A-Za-z0-9._-]{1,63})"), False),
    "smartrecruiters": (re.compile(r"jobs\.smartrecruiters\.com/([A-Za-z0-9._-]{1,80})"), True),
    "recruitee": (re.compile(r"https?://([a-z0-9-]{1,63})\.recruitee\.com"), False),
    "breezy": (re.compile(r"https?://([a-z0-9-]{1,63})\.breezy\.hr"), False),
    "personio": (re.compile(r"https?://([a-z0-9-]{1,63})\.jobs\.personio\.(?:de|com)"), False),
}
#: Path words that are pages of a platform, not a company.
_NOT_COMPANIES = frozenset(
    {"api", "embed", "static", "assets", "jobs", "j", "www", "robots.txt", "sitemap.xml", "careers"}
)


class BoardState(StrEnum):
    CANDIDATE = "candidate"
    ACTIVE = "active"
    DEAD = "dead"


@dataclass(frozen=True, slots=True)
class BoardEntry:
    ats: str
    slug: str
    state: BoardState = BoardState.CANDIDATE
    failures: int = 0
    open_roles: int = 0
    suitable: int = 0
    checked_at: str = ""


Book = dict[tuple[str, str], BoardEntry]
#: Reads one board; raises on failure.
Reader = Callable[[str, str], Any]


def links_in(text: str) -> list[tuple[str, str]]:
    """Every platform board named by a link in the text, each once, first seen first."""
    found: dict[tuple[str, str], None] = {}
    for ats, (pattern, keeps_case) in _LINKS.items():
        for match in pattern.finditer(text):
            slug = unquote(match.group(1)).strip()
            slug = slug if keeps_case else slug.lower()
            if slug.lower() in _NOT_COMPANIES or not slug:
                continue
            found[(ats, slug)] = None
    return list(found)


def add_candidates(book: Book, boards: Iterable[tuple[str, str]]) -> int:
    """Add boards the book has not seen; return how many were new."""
    added = 0
    for ats, slug in boards:
        if (ats, slug) not in book:
            book[(ats, slug)] = BoardEntry(ats, slug)
            added += 1
    return added


def due(book: Book, limit: int = CHECKS_PER_RUN) -> list[BoardEntry]:
    """Boards to read this run: never-checked candidates first, then the stalest active ones."""
    fresh = [e for e in book.values() if e.state is BoardState.CANDIDATE]
    stale = sorted(
        (e for e in book.values() if e.state is BoardState.ACTIVE), key=lambda e: e.checked_at
    )
    return [*fresh, *stale][:limit]


def _throttled(error: Exception) -> bool:
    status = getattr(error, "details", None)
    status = status.get("status") if isinstance(status, dict) else None
    return isinstance(error, TransientError) and (status == 429 or "429" in str(error))


async def check(
    book: Book,
    read: Reader,
    *,
    limit: int = CHECKS_PER_RUN,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    pause: Callable[[], Any] | None = None,
    fit: BoardFit = NO_CHOICES,
) -> dict[str, int]:
    """Read the due boards and update the book. Returns counts for the run."""
    counts = {"read": 0, "failed": 0, "died": 0, "skipped_throttled": 0}
    throttles: dict[str, int] = {}
    for entry in due(book, limit):
        if throttles.get(entry.ats, 0) >= THROTTLE_STOP:
            counts["skipped_throttled"] += 1
            continue
        stamp = now().isoformat()
        try:
            jobs: Sequence[RawJob] = await read(entry.ats, entry.slug)
        except Exception as error:  # a board that cannot be read is a fact, not a crash
            if _throttled(error):
                throttles[entry.ats] = throttles.get(entry.ats, 0) + 1
                continue
            failures = entry.failures + 1
            never_worked = entry.state is BoardState.CANDIDATE
            gone = never_worked and not isinstance(error, TransientError)
            state = BoardState.DEAD if gone or failures >= DEAD_AFTER_FAILURES else entry.state
            book[(entry.ats, entry.slug)] = replace(
                entry, failures=failures, state=state, checked_at=stamp
            )
            counts["failed"] += 1
            counts["died"] += state is BoardState.DEAD
        else:
            throttles[entry.ats] = 0
            score = score_board(entry.ats, entry.slug, jobs, fit)
            book[(entry.ats, entry.slug)] = BoardEntry(
                entry.ats,
                entry.slug,
                BoardState.ACTIVE,
                0,
                score.open_roles,
                score.suitable,
                stamp,
            )
            counts["read"] += 1
        if pause is not None:
            await pause()
    return counts


def boards_to_search(book: Book, *, keep: int = 60) -> dict[str, list[str]]:
    """The active boards with suitable roles, best first, by platform."""
    ranked = sorted(
        (e for e in book.values() if e.state is BoardState.ACTIVE and e.suitable > 0),
        key=lambda e: (-e.suitable, -e.open_roles),
    )[:keep]
    boards: dict[str, list[str]] = {}
    for entry in ranked:
        boards.setdefault(entry.ats, []).append(entry.slug)
    return boards


def to_json(book: Book) -> list[dict[str, Any]]:
    return [
        {
            "ats": e.ats,
            "slug": e.slug,
            "state": e.state.value,
            "failures": e.failures,
            "open_roles": e.open_roles,
            "suitable": e.suitable,
            "checked_at": e.checked_at,
        }
        for e in book.values()
    ]


def from_json(rows: Any) -> Book:
    """A damaged or foreign file reads as an empty book, row by row."""
    book: Book = {}
    for row in rows if isinstance(rows, list) else []:
        try:
            entry = BoardEntry(
                str(row["ats"]),
                str(row["slug"]),
                BoardState(row.get("state", "candidate")),
                int(row.get("failures", 0)),
                int(row.get("open_roles", 0)),
                int(row.get("suitable", 0)),
                str(row.get("checked_at", "")),
            )
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if entry.ats in _LINKS and entry.slug:
            book[(entry.ats, entry.slug)] = entry
    return book
