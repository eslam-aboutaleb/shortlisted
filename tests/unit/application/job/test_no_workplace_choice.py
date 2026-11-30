"""With no workplace choice made, an on-site role is kept everywhere.

The user's rule: on-site work is filtered only when they chose remote-only.
This walks the whole pipeline with default preferences - no workplace types,
no locations, no country - and asserts an on-site posting survives every
stage, plus the two places that read the choice (the search matrix and the
read path) report "not remote-only" when nothing was chosen.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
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

from app.application.job.discovery import DiscoverJobsUseCase
from app.application.job.filters import FilterReason
from app.application.job.search_matrix import expand
from app.application.job.search_results import remote_only_chosen
from app.domain.common.clock import FrozenClock, SequentialGenerator
from app.domain.common.ids import CandidateId
from app.domain.job.events import JOB_FILTERED
from app.domain.job.workplace import RemoteType
from app.domain.job_search.preferences import SearchLimits, SearchPreferences
from app.domain.ports import RawJob, RemoteScope

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
CANDIDATE = CandidateId("c1")


def _prefs(**overrides: object) -> SearchPreferences:
    """What a candidate who chose a role and nothing else has."""
    fields: dict[str, object] = {
        "included_roles": ("AI Engineer",),
        "limits": SearchLimits(discover=50, shortlist=25, prepare=10, submit=5),
    }
    fields.update(overrides)
    return SearchPreferences(**fields)  # type: ignore[arg-type]


def _onsite(index: int) -> RawJob:
    return RawJob(
        source="fake",
        external_id=f"ext-{index}",
        url=f"https://example.com/jobs/{index}",
        title="AI Engineer",
        description_html="<p>Build models on site.</p>",
        company_raw=f"Acme {index}",
        location_raw="Cairo, Egypt",
        remote=False,
        posted_at=NOW - timedelta(days=1),
    )


def _use_case(*sources: Any) -> tuple[DiscoverJobsUseCase, Any, Any]:
    bus, job_store = FakeEventBus(), FakeJobStore()
    use_case = DiscoverJobsUseCase(
        sources=sources,
        fx_provider=FakeFXRateProvider(),
        event_bus=bus,
        search_run_store=FakeSearchRunStore(),
        search_matrix_store=FakeSearchMatrixStore(),
        job_store=job_store,
        clock=FrozenClock(start=NOW),
        id_generator=SequentialGenerator(prefix="job"),
    )
    return use_case, bus, job_store


async def test_an_onsite_posting_survives_a_run_where_no_choice_was_made() -> None:
    use_case, bus, job_store = _use_case(FakeJobSource([_onsite(1), _onsite(2), _onsite(3)]))

    summary = await use_case.execute(candidate_id=CANDIDATE, preferences=_prefs(), run_key="run-1")

    assert summary.discovered == 3
    saved = [job for _, jobs, _ in job_store.saved for job in jobs]
    assert [job.remote_type for job in saved] == [RemoteType.ONSITE] * 3
    rejected_for_workplace = [
        event
        for event in bus.by_name(JOB_FILTERED)
        if FilterReason.WORKPLACE_NOT_OFFERED in tuple(event.payload.get("reasons", ()))
    ]
    assert rejected_for_workplace == []


def test_the_search_matrix_asks_for_every_arrangement_when_none_was_chosen() -> None:
    matrix = expand(_prefs())

    assert matrix.entries
    assert all(entry.query.remote_only is False for entry in matrix.entries)
    assert all(entry.query.remote_scope is RemoteScope.UNKNOWN for entry in matrix.entries)


def test_the_read_path_does_not_call_an_unchosen_preference_remote_only() -> None:
    assert remote_only_chosen(_prefs()) is False
    assert remote_only_chosen(_prefs(workplace_types=(RemoteType.REMOTE,))) is True


def test_a_remote_scope_alone_is_not_a_workplace_choice() -> None:
    """A remote reach preference must not turn into a remote-only filter."""
    matrix = expand(_prefs(remote_scope=RemoteScope.GLOBAL))

    assert all(entry.query.remote_only is True for entry in matrix.entries)
    assert remote_only_chosen(_prefs(remote_scope=RemoteScope.GLOBAL)) is False
