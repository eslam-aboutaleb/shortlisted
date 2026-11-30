"""Real PostgreSQL: a decision is one row, scoped to its candidate, and removing it deletes it."""

from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.domain.job.user_decision import build_decision
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.repositories.sql.user_decision import SqlUserDecisionRepository

pytestmark = pytest.mark.integration


@pytest.fixture
async def sessions(settings):
    engine = build_engine(settings)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


async def test_a_repeated_decision_is_one_row_and_keeps_its_first_time(sessions):
    candidate = str(uuid4())
    async with sessions.begin() as session:
        repo = SqlUserDecisionRepository(session)
        first = await repo.record(
            candidate, build_decision("exclude_company", "Acme, Inc.", "slow")
        )
    async with sessions.begin() as session:
        repo = SqlUserDecisionRepository(session)
        again = await repo.record(candidate, build_decision("exclude_company", "ACME", "rude"))
        rows = await repo.list(candidate)
    assert len(rows) == 1
    assert rows[0].reason == "rude"
    assert again.decided_at == first.decided_at


async def test_decisions_are_scoped_to_their_candidate_and_filtered_by_kind(sessions):
    mine, theirs = str(uuid4()), str(uuid4())
    async with sessions.begin() as session:
        repo = SqlUserDecisionRepository(session)
        await repo.record(mine, build_decision("skip", "job-1"))
        await repo.record(mine, build_decision("approve", "job-2"))
        await repo.record(theirs, build_decision("skip", "job-3"))
        assert {d.subject for d in await repo.list(mine)} == {"job-1", "job-2"}
        assert [d.subject for d in await repo.list(mine, kind="skip")] == ["job-1"]
        assert [d.subject for d in await repo.list(theirs)] == ["job-3"]


async def test_removing_a_decision_deletes_it_and_reports_whether_one_existed(sessions):
    candidate = str(uuid4())
    async with sessions.begin() as session:
        repo = SqlUserDecisionRepository(session)
        await repo.record(candidate, build_decision("skip", "job-1"))
        assert await repo.remove(candidate, "skip", " JOB-1 ") is True
        assert await repo.remove(candidate, "skip", "job-1") is False
        assert await repo.list(candidate) == []
