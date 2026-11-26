"""The candidate's "not interested" decision (plan 41, workstream B).

The decision is the one piece of candidate state that is neither a
posting status nor a pipeline artefact, so these tests pin the four
things that make it safe to keep:

* it survives the transaction that wrote it, because "stays dismissed
  across sessions" is the whole point of the table;
* it belongs to exactly one candidate, so a dismissal is not a
  capability another candidate can inherit by asking about the same
  posting;
* a re-mark is one decision with the first instant, not a second row;
* an undo is a delete, so a restored posting is indistinguishable from
  one never dismissed.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from tests.integration._persistent_uow import PersistentUnitOfWork

from app.domain.common.ids import CandidateId, JobId
from app.domain.job.interest import NotInterestedDecision, normalize_reason
from app.infrastructure.db.repositories.in_memory._base import MemorySession

pytestmark = pytest.mark.unit

CANDIDATE = CandidateId("interest-candidate")
OTHER = CandidateId("interest-other")
DECIDED_AT = datetime(2026, 10, 15, 9, 30, tzinfo=UTC)


@pytest.fixture
def shared() -> MemorySession:
    """One session shared across the transactions of a test.

    The in-memory UoW builds a fresh session per transaction, so a
    decision's durability is only observable over a shared one. Fresh
    per test, so no test sees another test's rows.
    """
    return MemorySession()


async def test_a_recorded_decision_is_readable_by_the_next_transaction(
    shared: MemorySession,
) -> None:
    async with PersistentUnitOfWork(shared) as uow:
        await uow.repositories.not_interested.mark(
            NotInterestedDecision(
                candidate_id=CANDIDATE,
                job_id=JobId("job-1"),
                reason="Not the stack I want",
            )
        )
        await uow.commit()

    async with PersistentUnitOfWork(shared) as uow:
        stored = await uow.repositories.not_interested.get(
            JobId("job-1"), candidate_id=CANDIDATE
        )

    assert stored is not None
    assert stored.job_id == JobId("job-1")
    assert stored.reason == "Not the stack I want"


async def test_a_decision_is_invisible_to_another_candidate(
    shared: MemorySession,
) -> None:
    async with PersistentUnitOfWork(shared) as uow:
        await uow.repositories.not_interested.mark(
            NotInterestedDecision(candidate_id=CANDIDATE, job_id=JobId("shared-job"))
        )
        await uow.commit()

    async with PersistentUnitOfWork(shared) as uow:
        foreign = await uow.repositories.not_interested.get(
            JobId("shared-job"), candidate_id=OTHER
        )
        marked = await uow.repositories.not_interested.marked_job_ids(
            OTHER, [JobId("shared-job")]
        )

    # Somebody else's dismissal must read as an ordinary posting, never
    # as data the reader is allowed to see.
    assert foreign is None
    assert marked == frozenset()


async def test_marking_twice_keeps_one_decision_with_the_first_instant(
    shared: MemorySession,
) -> None:
    async with PersistentUnitOfWork(shared) as uow:
        first = await uow.repositories.not_interested.mark(
            NotInterestedDecision(
                candidate_id=CANDIDATE,
                job_id=JobId("job-1"),
                reason="First reason",
                decided_at=DECIDED_AT,
            )
        )
        second = await uow.repositories.not_interested.mark(
            NotInterestedDecision(
                candidate_id=CANDIDATE, job_id=JobId("job-1"), reason="Second reason"
            )
        )
        await uow.commit()

    async with PersistentUnitOfWork(shared) as uow:
        stored = await uow.repositories.not_interested.get(
            JobId("job-1"), candidate_id=CANDIDATE
        )
        rows = shared.committed.get("job_not_interested", [])

    assert first.decided_at == DECIDED_AT
    # The correction lands; the instant the candidate made up their mind
    # does not move.
    assert second.reason == "Second reason"
    assert second.decided_at == DECIDED_AT
    assert stored is not None
    assert stored.reason == "Second reason"
    assert len(rows) == 1


async def test_unmarking_removes_the_decision_and_reports_what_happened(
    shared: MemorySession,
) -> None:
    async with PersistentUnitOfWork(shared) as uow:
        await uow.repositories.not_interested.mark(
            NotInterestedDecision(candidate_id=CANDIDATE, job_id=JobId("job-1"))
        )
        await uow.commit()

    async with PersistentUnitOfWork(shared) as uow:
        removed = await uow.repositories.not_interested.unmark(
            JobId("job-1"), candidate_id=CANDIDATE
        )
        again = await uow.repositories.not_interested.unmark(
            JobId("job-1"), candidate_id=CANDIDATE
        )
        await uow.commit()

    async with PersistentUnitOfWork(shared) as uow:
        stored = await uow.repositories.not_interested.get(
            JobId("job-1"), candidate_id=CANDIDATE
        )

    assert removed is True
    # Undoing an undo is not a failure: the endpoint is a toggle a UI
    # may fire twice.
    assert again is False
    assert stored is None


async def test_unmarking_another_candidates_decision_removes_nothing(
    shared: MemorySession,
) -> None:
    async with PersistentUnitOfWork(shared) as uow:
        await uow.repositories.not_interested.mark(
            NotInterestedDecision(candidate_id=CANDIDATE, job_id=JobId("job-1"))
        )
        await uow.commit()

    async with PersistentUnitOfWork(shared) as uow:
        removed = await uow.repositories.not_interested.unmark(
            JobId("job-1"), candidate_id=OTHER
        )
        await uow.commit()

    async with PersistentUnitOfWork(shared) as uow:
        stored = await uow.repositories.not_interested.get(
            JobId("job-1"), candidate_id=CANDIDATE
        )

    assert removed is False
    assert stored is not None


async def test_marked_job_ids_answers_only_about_the_ids_it_was_asked(
    shared: MemorySession,
) -> None:
    async with PersistentUnitOfWork(shared) as uow:
        for job in ("job-1", "job-3"):
            await uow.repositories.not_interested.mark(
                NotInterestedDecision(candidate_id=CANDIDATE, job_id=JobId(job))
            )
        await uow.commit()

    async with PersistentUnitOfWork(shared) as uow:
        marked = await uow.repositories.not_interested.marked_job_ids(
            CANDIDATE, [JobId("job-1"), JobId("job-2"), JobId("job-3"), JobId("job-4")]
        )

    assert marked == {JobId("job-1"), JobId("job-3")}


@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        ("Moving abroad", "Moving abroad"),
        ("  padded  ", "padded"),
        ("", None),
        ("   ", None),
        (None, None),
    ],
)
def test_a_reason_is_trimmed_and_a_blank_one_is_no_reason(
    typed: str | None, stored: str | None
) -> None:
    assert normalize_reason(typed) == stored
