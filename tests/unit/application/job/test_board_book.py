"""The board book keeps board state across runs and is polite to platforms."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.application.job.board_book import (
    BoardState,
    add_candidates,
    boards_to_search,
    check,
    due,
    from_json,
    links_in,
    to_json,
)
from app.application.job.board_scan import BoardFit
from app.domain.common.errors import PermanentError, TransientError
from app.domain.ports import RawJob

pytestmark = pytest.mark.unit


def _job(title: str, *, remote: bool = True, place: str = "Worldwide") -> RawJob:
    return RawJob(
        source="x",
        external_id=title,
        url="https://x.example/" + title,
        title=title,
        description_html="Work from anywhere",
        company_raw="Acme",
        location_raw=place,
        remote=remote,
    )


def test_links_find_every_platform_once_and_skip_page_words() -> None:
    text = (
        "apply at https://jobs.ashbyhq.com/Acme/123 or https://jobs.ashbyhq.com/acme/456, "
        "https://job-boards.greenhouse.io/embed/x https://boards.greenhouse.io/beta "
        "https://jobs.smartrecruiters.com/DeliveryHero/77 https://hostaway.recruitee.com/o/x "
        "https://almentor.breezy.hr/p/1 https://personio.jobs.personio.de/job/9 "
        "https://apply.workable.com/j/ABC https://example.com/jobs.lever.co"
    )
    assert links_in(text) == [
        ("ashby", "acme"),
        ("greenhouse", "beta"),
        ("smartrecruiters", "DeliveryHero"),
        ("recruitee", "hostaway"),
        ("breezy", "almentor"),
        ("personio", "personio"),
    ]


def test_candidates_are_added_once_and_checked_before_stale_active_boards() -> None:
    book = {}
    assert add_candidates(book, [("ashby", "a"), ("ashby", "a"), ("lever", "b")]) == 2
    assert add_candidates(book, [("ashby", "a")]) == 0
    assert [e.slug for e in due(book, limit=1)] == ["a"]


async def test_a_good_read_activates_and_scores_and_the_file_round_trips() -> None:
    book: dict = {}
    add_candidates(book, [("ashby", "good")])

    async def read(ats: str, slug: str):
        return [_job("Python Engineer"), _job("Cook", remote=False, place="Cairo")]

    fit = BoardFit(roles=("python",), remote_only=True)
    counts = await check(book, read, now=lambda: datetime(2026, 11, 29, tzinfo=UTC), fit=fit)
    entry = book[("ashby", "good")]
    assert counts["read"] == 1 and entry.state is BoardState.ACTIVE
    assert (entry.open_roles, entry.suitable) == (2, 1)
    assert boards_to_search(book) == {"ashby": ["good"]}
    assert from_json(to_json(book)) == book
    assert from_json("garbage") == {} and from_json([{"ats": "nope", "slug": "x"}]) == {}


async def test_a_missing_board_dies_at_once_but_a_flaky_active_one_needs_three_failures() -> None:
    book: dict = {}
    add_candidates(book, [("lever", "gone")])

    async def missing(ats: str, slug: str):
        raise PermanentError("404")

    await check(book, missing)
    assert book[("lever", "gone")].state is BoardState.DEAD
    assert due(book) == []

    book = {}
    add_candidates(book, [("lever", "flaky")])

    async def ok(ats: str, slug: str):
        return [_job("Python Engineer")]

    async def down(ats: str, slug: str):
        raise TransientError("503")

    await check(book, ok)
    for expected_failures in (1, 2):
        await check(book, down)
        assert book[("lever", "flaky")].failures == expected_failures
        assert book[("lever", "flaky")].state is BoardState.ACTIVE
    await check(book, down)
    assert book[("lever", "flaky")].state is BoardState.DEAD
    await check(book, ok)  # a dead board is not read again
    assert book[("lever", "flaky")].state is BoardState.DEAD


async def test_three_throttles_in_a_row_stop_that_platform_for_the_run_only() -> None:
    book: dict = {}
    add_candidates(book, [("workable", f"w{i}") for i in range(6)] + [("ashby", "fine")])
    asked: list[str] = []

    async def read(ats: str, slug: str):
        asked.append(slug)
        if ats == "workable":
            raise TransientError("too many requests", details={"status": 429})
        return [_job("Python Engineer")]

    counts = await check(book, read)
    assert [s for s in asked if s.startswith("w")] == ["w0", "w1", "w2"]
    assert counts["skipped_throttled"] == 3 and counts["read"] == 1
    # Throttled boards were not blamed: still candidates with no failures.
    assert all(
        e.failures == 0 and e.state is BoardState.CANDIDATE
        for e in book.values()
        if e.ats == "workable"
    )


async def test_the_pause_runs_between_reads() -> None:
    book: dict = {}
    add_candidates(book, [("ashby", "a"), ("ashby", "b")])
    pauses: list[int] = []

    async def read(ats: str, slug: str):
        return []

    async def pause() -> None:
        pauses.append(1)

    await check(book, read, pause=pause)
    assert len(pauses) == 2
