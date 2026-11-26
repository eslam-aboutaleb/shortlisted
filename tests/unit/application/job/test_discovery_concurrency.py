"""Sources overlap within a budget; failed sources never discard successful work."""

import asyncio

import pytest
from tests.unit.application.job.test_discovery import (
    SOURCE_SKIPPED,
    FakeCompliancePolicy,
    FakeSource,
    Harness,
    RecordingSleeper,
    _raw_job,
)

pytestmark = pytest.mark.unit


async def test_sources_overlap_but_never_exceed_the_parallel_budget():
    started = asyncio.Event()
    release = asyncio.Event()
    active = 0
    peak = 0

    class Source(FakeSource):
        def __init__(self, index):
            super().__init__([_raw_job(index=index, company=f"Employer {index}")])
            self.name = f"source-{index}"

        async def search(self, query):
            nonlocal active, peak
            active += 1
            peak = max(active, peak)
            if active == 2:
                started.set()
            try:
                await release.wait()
                return await super().search(query)
            finally:
                active -= 1

    sources = [Source(index) for index in range(3)]
    harness = Harness(*sources, source_concurrency=2)
    task = asyncio.create_task(harness.run())
    try:
        await asyncio.wait_for(started.wait(), 1)
        assert peak == 2
    finally:
        release.set()
    summary = await task
    assert summary.raw == 3
    assert peak == 2
    assert all(source.search_calls for source in sources)


async def test_provider_deadline_preserves_other_sources_and_reports_partial_failure():
    class HungSource(FakeSource):
        name = "hung"

        async def search(self, query):
            await asyncio.Event().wait()

    good = FakeSource([_raw_job(index=1)])
    harness = Harness(
        good, HungSource(), source_timeout_seconds=0.01, source_attempts=1
    )
    summary = await harness.run()
    assert summary.raw == 1
    assert summary.sources_skipped == ("hung",)
    assert len(harness.bus.by_name(SOURCE_SKIPPED)) == 1


async def test_unclassified_provider_errors_are_bounded_and_do_not_expose_secrets():
    class BrokenSource(FakeSource):
        name = "broken"

        async def search(self, query):
            self.search_calls.append(query)
            raise RuntimeError("provider token=secret")

    source = BrokenSource()
    sleeper = RecordingSleeper()
    harness = Harness(source, sleeper=sleeper)
    summary = await harness.run()
    assert summary.sources_skipped == ("broken",)
    assert len(source.search_calls) == 2
    assert len(sleeper.delays) == 1
    assert "secret" not in str(harness.bus.by_name(SOURCE_SKIPPED))


async def test_stuck_configuration_does_not_lose_another_sources_results_or_invent_a_query():
    class Source(FakeSource):
        name = "stuck-config"

        async def is_configured(self):
            await asyncio.Event().wait()

    harness = Harness(
        FakeSource([_raw_job(index=1)]), Source(), source_timeout_seconds=0.01
    )
    summary = await harness.run()
    assert summary.raw == 1
    assert summary.sources_skipped == ("stuck-config",)
    assert summary.sources_queried == ("fake",)


async def test_stuck_compliance_check_is_inside_its_sources_deadline():
    class Policy(FakeCompliancePolicy):
        async def check(self, host, *, purpose):
            if host == "slow-policy":
                await asyncio.Event().wait()
            return await super().check(host, purpose=purpose)

    slow = FakeSource([])
    slow.name = "slow-policy"
    harness = Harness(
        FakeSource([_raw_job(index=1)]),
        slow,
        compliance=Policy(),
        source_timeout_seconds=0.01,
    )
    summary = await asyncio.wait_for(harness.run(), 1)
    assert summary.raw == 1
    assert summary.sources_skipped == ("slow-policy",)
    assert summary.sources_queried == ("fake",)


async def test_source_budget_preserves_results_received_before_a_later_query_stalls():
    class Source(FakeSource):
        async def search(self, query):
            if self.search_calls:
                await asyncio.Event().wait()
            return await super().search(query)

    source = Source([_raw_job(index=1)])
    summary = await Harness(
        source, source_budget_seconds=0.02, source_interval_seconds=0
    ).run(included_roles=("Python", "Rust"))
    assert summary.raw == 1
    assert summary.sources_skipped == ("fake",)
