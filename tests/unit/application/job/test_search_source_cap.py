from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from app.application.job.search_workflow import MAX_SOURCES_PER_PASS, bounded_sources


def boards(count: int) -> tuple[Any, ...]:
    return tuple(SimpleNamespace(name="ashby", board=f"b{i}") for i in range(count))


def test_every_board_of_a_typical_setup_is_read() -> None:
    configured = boards(9)

    assert bounded_sources(configured) == configured


def test_the_cap_still_bounds_a_pass_and_keeps_configured_order() -> None:
    configured = boards(MAX_SOURCES_PER_PASS + 5)

    kept = bounded_sources(configured)

    assert kept == configured[:MAX_SOURCES_PER_PASS]
