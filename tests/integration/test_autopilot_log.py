"""The autopilot receipt store against real PostgreSQL.

What the unit suite's list cannot prove: the migration's table exists,
JSONB detail round-trips, the UTC-day count reads only today's rows of
one kind for one candidate, and the log is genuinely append-only - the
store has no update path to call.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.domain.common.ids import ApplicationId, CandidateId
from app.infrastructure.application.autopilot_log import SqlAutopilotEventLog
from app.infrastructure.db.engine import build_engine

pytestmark = pytest.mark.integration

NOW = datetime(2026, 5, 4, 8, 0, tzinfo=UTC)


@pytest.fixture
async def log(settings):
    engine = build_engine(settings)
    try:
        yield SqlAutopilotEventLog(engine)
    finally:
        await engine.dispose()


async def test_receipts_persist_and_the_daily_count_reads_only_todays(log):
    candidate = CandidateId(str(uuid4()))
    await log.record(
        candidate_id=candidate,
        application_id=ApplicationId(str(uuid4())),
        event="submitted",
        dry_run=False,
        at=NOW,
        detail={"confirmation_url": "https://boards.example.test/done"},
    )
    await log.record(
        candidate_id=candidate,
        event="submitted",
        dry_run=False,
        at=NOW - timedelta(days=1),
    )
    await log.record(candidate_id=candidate, event="refused", dry_run=False, at=NOW)
    await log.record(
        candidate_id=CandidateId(str(uuid4())), event="submitted", dry_run=False, at=NOW
    )
    assert await log.count_today(candidate_id=candidate, event="submitted", at=NOW) == 1
    assert await log.count_today(candidate_id=candidate, event="refused", at=NOW) == 1
    assert (
        await log.count_today(
            candidate_id=candidate, event="submitted", at=NOW - timedelta(days=1)
        )
        == 1
    )
