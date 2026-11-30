"""The activity feed shows what ran and how far it got, and nothing it was given or returned."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.application.capabilities.operations import (
    InMemoryOperationStore,
    OperationService,
    OperationState,
)

pytestmark = pytest.mark.unit


async def test_the_feed_is_newest_first_scoped_to_the_principal_and_bounded() -> None:
    clock = [datetime(2026, 11, 29, tzinfo=UTC)]
    service = OperationService(InMemoryOperationStore(), now=lambda: clock[0])
    for index in range(4):
        clock[0] += timedelta(minutes=1)
        await service.start("me", "search_jobs", f"k{index}", {"query": f"q{index}"})
    await service.start("someone-else", "search_jobs", "other", {"query": "private"})

    rows = await service.recent("me", limit=3)

    assert [row["created_at"] for row in rows] == sorted(
        (row["created_at"] for row in rows), reverse=True
    )
    assert len(rows) == 3
    assert all(row["tool"] == "search_jobs" and row["state"] == "queued" for row in rows)
    assert len(await service.recent("me")) == 4
    assert await service.recent("nobody") == []


async def test_a_row_carries_progress_numbers_but_no_input_or_result_bodies() -> None:
    service = OperationService(InMemoryOperationStore())
    record, _ = await service.start("me", "search_jobs", "k", {"query": "secret terms"})
    await service.transition("me", record.id, OperationState.RUNNING)
    await service.transition(
        "me",
        record.id,
        OperationState.SUCCEEDED,
        result={
            "phase": "discovery",
            "round": 3,
            "qualifying_total": 2,
            "jobs": [{"title": "posting text"}],
            "query": "machine learning engineer",
        },
    )

    (row,) = await service.recent("me")

    assert row["state"] == "succeeded" and row["terminal"] is True
    assert row["progress"] == {
        "phase": "discovery",
        "round": 3,
        "qualifying_total": 2,
        "query": "machine learning engineer",
    }
    assert "secret terms" not in str(row)
    assert "posting text" not in str(row)
    assert row["error_code"] is None


async def test_an_uncertain_outcome_shows_its_error_code() -> None:
    service = OperationService(InMemoryOperationStore())
    record, _ = await service.start("me", "search_jobs", "k", {})
    await service.transition("me", record.id, OperationState.RUNNING)
    await service.transition(
        "me", record.id, OperationState.UNCERTAIN, result={"error": {"code": "uncertain_outcome"}}
    )
    (row,) = await service.recent("me")
    assert (row["state"], row["error_code"]) == ("uncertain", "uncertain_outcome")
