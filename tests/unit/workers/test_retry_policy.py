"""What happens to a run after a failed attempt: retry with backoff, or surface."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.domain.common.clock import FrozenClock
from app.domain.common.errors import (
    AuthenticationError,
    BlockedError,
    NeedsUserActionError,
    PermanentError,
    TransientError,
    UnknownError,
)
from app.domain.common.ids import ApplicationId, CandidateId
from app.workers.checkpoints import (
    STATUS_FAILED,
    InMemoryWorkflowRunStore,
    decide_retry,
    record_failure,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "error",
    [
        PermanentError("x"),
        NeedsUserActionError("x"),
        BlockedError("x"),
        AuthenticationError("x"),
    ],
)
def test_classes_the_taxonomy_forbids_are_never_retried(error: Exception) -> None:
    decision = decide_retry(error, attempt=1, max_attempts=5)

    assert not decision.retry and decision.countdown is None
    assert decision.code == error.code  # type: ignore[attr-defined]


def test_a_transient_failure_backs_off_exponentially_up_to_the_clamp() -> None:
    delays = [
        decide_retry(TransientError("x"), attempt=n, max_attempts=9, max_delay_seconds=10).countdown
        for n in (1, 2, 3, 4, 5)
    ]

    assert delays == [1.0, 2.0, 4.0, 8.0, 10.0]


def test_a_transient_failure_stops_when_the_attempts_are_spent() -> None:
    decision = decide_retry(TransientError("x"), attempt=3, max_attempts=3)

    assert not decision.retry and "budget" in decision.reason


def test_an_unclassified_failure_is_retried_exactly_once() -> None:
    first = decide_retry(RuntimeError("boom"), attempt=1, max_attempts=5, base_delay_seconds=3)
    second = decide_retry(UnknownError("x"), attempt=2, max_attempts=5)

    assert first.retry and first.countdown == 3 and first.code == "RuntimeError"
    assert not second.retry


async def test_a_failed_attempt_is_recorded_and_leaves_the_run_failed() -> None:
    store = InMemoryWorkflowRunStore(FrozenClock(datetime(2026, 1, 1, tzinfo=UTC)))
    run = await store.open(
        candidate_id=CandidateId("c"), kind="apply", application_id=ApplicationId("a")
    )

    decision = await record_failure(
        store, run_id=run.id, attempt=1, error=TransientError("x"), max_attempts=3
    )

    assert decision.retry
    assert (await store.get(run.id)).status == STATUS_FAILED  # type: ignore[union-attr]
    attempts = [e for e in store.events if e["run_id"] == run.id and "attempt" in str(e["name"])]
    assert attempts, "the attempt was written to the run's log"
    assert await store.stranded() == ()
    assert [r.id for r in await store.runs_for_application(ApplicationId("a"))] == [run.id]
    await store.mark_paused(run.id, reason="needs a person")
    assert (await store.get(run.id)).is_paused  # type: ignore[union-attr]
    assert await store.resume_point(run.id) is None
