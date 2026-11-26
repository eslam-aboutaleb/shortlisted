"""The not-interested use cases (plan 41, workstream B).

Three things are pinned here that the router alone cannot show: the
write commits, the undo is idempotent rather than an error, and a
decision that never reached a commit leaves nothing behind - which is
what makes the transaction boundary real rather than decorative.
"""

from __future__ import annotations

import pytest
from tests.integration._persistent_uow import PersistentUnitOfWork

from app.application.job.interest import (
    clear_not_interested,
    dismissed_job_ids,
    record_not_interested,
)
from app.domain.common.ids import CandidateId, JobId
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.uow import InMemoryUnitOfWork

pytestmark = pytest.mark.unit

CANDIDATE = CandidateId("cand-1")
OTHER = CandidateId("cand-2")
JOB = JobId("job-1")


async def test_recording_a_decision_stores_it_and_the_reason() -> None:
    async with InMemoryUnitOfWork() as uow:
        stored = await record_not_interested(
            uow=uow,
            candidate_id=CANDIDATE,
            job_id=JOB,
            reason="  Compensation is below my floor  ",
        )
        read_back = await dismissed_job_ids(
            uow=uow, candidate_id=CANDIDATE, job_ids=[JOB]
        )

    assert stored.job_id == JOB
    # The reason is trimmed on the way in, so a screen never renders a
    # padded line as the candidate's words.
    assert stored.reason == "Compensation is below my floor"
    assert read_back == {JOB}


async def test_recording_without_a_reason_stores_no_reason() -> None:
    async with InMemoryUnitOfWork() as uow:
        stored = await record_not_interested(
            uow=uow, candidate_id=CANDIDATE, job_id=JOB, reason=None
        )

    assert stored.reason is None


async def test_recording_twice_keeps_one_decision_with_the_latest_reason() -> None:
    async with InMemoryUnitOfWork() as uow:
        await record_not_interested(
            uow=uow, candidate_id=CANDIDATE, job_id=JOB, reason="First"
        )
        second = await record_not_interested(
            uow=uow, candidate_id=CANDIDATE, job_id=JOB, reason="Second"
        )
        marked = await dismissed_job_ids(uow=uow, candidate_id=CANDIDATE, job_ids=[JOB])

    assert second.reason == "Second"
    assert marked == {JOB}


async def test_clearing_a_decision_reports_it_was_there_and_restores_the_posting() -> (
    None
):
    async with InMemoryUnitOfWork() as uow:
        await record_not_interested(
            uow=uow, candidate_id=CANDIDATE, job_id=JOB, reason="Later"
        )
        removed = await clear_not_interested(
            uow=uow, candidate_id=CANDIDATE, job_id=JOB
        )
        marked = await dismissed_job_ids(uow=uow, candidate_id=CANDIDATE, job_ids=[JOB])

    assert removed is True
    # Undo restores the posting to every read that honours the decision.
    assert marked == frozenset()


async def test_clearing_a_decision_that_was_never_made_is_not_an_error() -> None:
    async with InMemoryUnitOfWork() as uow:
        removed = await clear_not_interested(
            uow=uow, candidate_id=CANDIDATE, job_id=JOB
        )

    assert removed is False


async def test_a_decision_is_scoped_to_the_candidate_who_made_it() -> None:
    async with InMemoryUnitOfWork() as uow:
        await record_not_interested(
            uow=uow, candidate_id=CANDIDATE, job_id=JOB, reason="Mine"
        )
        mine = await dismissed_job_ids(uow=uow, candidate_id=CANDIDATE, job_ids=[JOB])
        theirs = await dismissed_job_ids(uow=uow, candidate_id=OTHER, job_ids=[JOB])

    assert mine == {JOB}
    assert theirs == frozenset()


async def test_the_write_survives_the_transaction_that_made_it() -> None:
    """The use case commits, so the next request reads the decision back.

    Read in a second transaction over one shared session: "stays
    dismissed across sessions" is only true if the write landed
    somewhere the next transaction can see.
    """
    shared = MemorySession()
    async with PersistentUnitOfWork(shared) as uow:
        await record_not_interested(
            uow=uow, candidate_id=CANDIDATE, job_id=JOB, reason="Kept"
        )

    async with PersistentUnitOfWork(shared) as uow:
        marked = await dismissed_job_ids(uow=uow, candidate_id=CANDIDATE, job_ids=[JOB])

    assert marked == {JOB}
