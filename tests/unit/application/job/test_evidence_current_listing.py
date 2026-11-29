"""A listing just read from the employer's board needs no second fetch."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.application.job.evidence import refresh_listing
from app.domain.common.clock import SequentialGenerator
from app.domain.common.ids import JobId
from app.domain.job.job import Job

pytestmark = pytest.mark.unit


class _CountingSource:
    name = "greenhouse"

    def __init__(self) -> None:
        self.fetches = 0

    async def is_configured(self) -> bool:
        return True

    async def get_job(self, job_url: str):  # pragma: no cover - must not run
        self.fetches += 1
        raise AssertionError("no fetch expected")


async def test_a_current_listing_is_recorded_as_refreshed_without_a_request() -> None:
    job = Job(
        id=JobId("j1"),
        source="greenhouse",
        source_job_id="1",
        title="ML Engineer",
        company="Acme",
        company_normalized="acme",
        description="Remote anywhere in the world.",
        job_url="https://boards.greenhouse.io/acme/jobs/1",
        fingerprint="fp",
    )
    source = _CountingSource()
    result = await refresh_listing(
        job,
        source=source,  # type: ignore[arg-type]
        country="EG",
        now=datetime(2026, 11, 29, tzinfo=UTC),
        ids=SequentialGenerator(prefix="job"),
        listing_is_current=True,
    )
    assert source.fetches == 0
    assert result.evidence["status"] == "refreshed"
    assert result.job.raw_source_data["agent_listing_evidence"]["status"] == "refreshed"
