"""The refresh window: a posting's own page needs longer than a config check.

A source that paces itself per host spends most of the refresh waiting for
its turn, so a window sized for `is_configured()` times the queue rather than
the fetch. This pins the window the pipeline actually hands the refresh.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from tests.fixtures.fakes import FakeJobSource
from tests.unit.application.job.test_discovery import (
    FakeEventBus,
    FakeFXRateProvider,
    FakeJobStore,
    FakeSearchMatrixStore,
    FakeSearchRunStore,
)

from app.application.job import evidence as evidence_module
from app.application.job.discovery import REFRESH_TIMEOUT_SECONDS, DiscoverJobsUseCase
from app.domain.common.clock import FrozenClock, SequentialGenerator
from app.domain.common.ids import CandidateId
from app.domain.job_search.preferences import SearchLimits, SearchPreferences
from app.domain.ports import RawJob

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
CANDIDATE = CandidateId("c1")


def _prefs(**overrides: object) -> SearchPreferences:
    fields: dict[str, object] = {
        "included_roles": ("AI Engineer",),
        "eligibility_country": "EG",
        "limits": SearchLimits(discover=50, shortlist=25, prepare=10, submit=5),
    }
    fields.update(overrides)
    return SearchPreferences(**fields)  # type: ignore[arg-type]


async def test_a_posting_refresh_gets_longer_than_the_config_check(monkeypatch: Any) -> None:
    seen: list[float] = []

    async def record(
        job: Any,
        *,
        source: Any,
        country: Any,
        now: Any,
        ids: Any,
        timeout_seconds: float,
        listing_is_current: bool = False,
    ) -> Any:
        del source, country, now, ids, listing_is_current
        seen.append(timeout_seconds)
        evidence = {"status": "unknown"}
        return SimpleNamespace(
            job=replace(
                job, raw_source_data={**job.raw_source_data, "agent_listing_evidence": evidence}
            )
        )

    monkeypatch.setattr(evidence_module, "refresh_listing", record)

    use_case = DiscoverJobsUseCase(
        sources=(FakeJobSource([_raw()]),),
        fx_provider=_fx(),
        event_bus=_bus(),
        search_run_store=_store(),
        search_matrix_store=_matrix_store(),
        job_store=_job_store(),
        clock=FrozenClock(start=NOW),
        id_generator=SequentialGenerator(prefix="job"),
    )
    await use_case.execute(candidate_id=CANDIDATE, preferences=_prefs(), run_key="run-1")

    assert seen, "no posting was refreshed"
    assert all(window == REFRESH_TIMEOUT_SECONDS for window in seen)
    assert REFRESH_TIMEOUT_SECONDS > 3


def _raw() -> Any:
    return RawJob(
        source="fake",
        external_id="ext-1",
        url="https://example.com/jobs/1",
        title="AI Engineer",
        description_html="<p>Build models.</p>",
        company_raw="Acme",
        location_raw="Cairo, Egypt",
        posted_at=NOW,
    )


def _fx() -> Any:
    return FakeFXRateProvider()


def _bus() -> Any:
    return FakeEventBus()


def _store() -> Any:
    return FakeSearchRunStore()


def _matrix_store() -> Any:
    return FakeSearchMatrixStore()


def _job_store() -> Any:
    return FakeJobStore()
