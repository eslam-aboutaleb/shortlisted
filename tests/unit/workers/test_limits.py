"""Unit tests: concurrency, daily and per-host limits are configuration, not code.

Three limits, all read from `Settings`:

* `BrowserSettings.max_concurrent` caps how many browser sessions may be open
  at once. A second caller waits for a slot rather than opening a second
  Chromium against the same profile.
* the daily application quota caps how many applications a candidate may start
  in one UTC day. Past it the refusal is a `BlockedError` — a budget refusal in
  the taxonomy's own words — so nothing retries it.
* `DiscoverySettings.rate_limit_per_host_rps` paces requests per host.

Each test varies the configured number and asserts the behaviour moves with it,
because a limiter that ignores its configuration looks exactly like a limiter
that is working.
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.config.settings import load_settings
from app.domain.common.errors import BlockedError
from app.domain.common.ids import CandidateId
from app.workers.limits import (
    BrowserSessionLimiter,
    DailyApplicationQuota,
    HostRateLimiter,
    InMemoryCounterStore,
    LimitPolicy,
)

LLM_MODELS: dict[str, str] = {
    "extraction": "test/extraction",
    "classification": "test/classification",
    "embeddings": "test/embeddings",
    "job_matching": "test/matching",
    "answer_generation": "test/answers",
    "validation": "test/validation",
}

CANDIDATE_ID = CandidateId("candidate-1")


def _settings(**overrides: object) -> object:
    return load_settings(_env_file=None, llm={"models": LLM_MODELS}, **overrides)


# ---------------------------------------------------------------------------
# The policy is the settings
# ---------------------------------------------------------------------------


def test_the_policy_reads_the_browser_concurrency_cap_from_settings() -> None:
    policy = LimitPolicy.from_settings(
        _settings(
            browser={"max_concurrent": 3}, discovery={"rate_limit_per_host_rps": 2.5}
        )
    )
    assert policy.max_concurrent_browser_sessions == 3
    assert policy.rate_limit_per_host_rps == 2.5


def test_changing_the_configured_cap_changes_the_policy() -> None:
    one = LimitPolicy.from_settings(_settings(browser={"max_concurrent": 1}))
    four = LimitPolicy.from_settings(_settings(browser={"max_concurrent": 4}))
    assert one.max_concurrent_browser_sessions != four.max_concurrent_browser_sessions


def test_the_per_host_interval_is_the_reciprocal_of_the_configured_rate() -> None:
    policy = LimitPolicy.from_settings(
        _settings(discovery={"rate_limit_per_host_rps": 0.5})
    )
    assert policy.host_interval_seconds == pytest.approx(2.0)


def test_the_daily_quota_comes_from_the_setting_when_one_is_declared() -> None:
    policy = LimitPolicy.from_settings(
        _settings(discovery={"max_applications_per_day": 12})
    )
    assert policy.max_applications_per_day == 12


def test_a_daily_quota_of_zero_means_unlimited_rather_than_none_allowed() -> None:
    """`0` is a deliberate "no cap", which is different from "not configured".

    Collapsing the two would let a typo in the setting silently remove the
    quota, which is the one failure mode a limit exists to prevent.
    """
    policy = LimitPolicy.from_settings(
        _settings(discovery={"max_applications_per_day": 0})
    )
    assert policy.max_applications_per_day == 0


def test_the_daily_quota_is_unset_rather_than_invented_when_the_setting_is_absent() -> (
    None
):
    """A settings object that does not declare the cap yields `None`, not a guess.

    `LimitPolicy` reads the value through a typed lookup rather than a default,
    so a configuration that never mentions the cap refuses nobody instead of
    picking a limit out of the air.
    """
    bare = SimpleNamespace(
        discovery=SimpleNamespace(
            rate_limit_per_host_rps=0.5,
            # The cap is simply not an attribute, which is what "no setting
            # declares it" looks like to a typed lookup.
        ),
        browser=SimpleNamespace(max_concurrent=2),
    )
    policy = LimitPolicy.from_settings(bare)
    assert policy.max_applications_per_day is None


# ---------------------------------------------------------------------------
# Browser session concurrency
# ---------------------------------------------------------------------------


async def _drive(limiter: BrowserSessionLimiter, *, count: int) -> list[str]:
    trace: list[str] = []
    lock = asyncio.Lock()

    async def one(name: str) -> None:
        async with limiter.hold():
            async with lock:
                trace.append(f"enter:{name}:{limiter.in_flight}")
            await asyncio.sleep(0.05)
            async with lock:
                trace.append(f"exit:{name}:{limiter.in_flight}")

    await asyncio.gather(*(one(str(index)) for index in range(count)))
    return trace


async def test_a_second_browser_session_waits_for_the_first_to_close() -> None:
    limiter = BrowserSessionLimiter(
        InMemoryCounterStore(),
        policy=LimitPolicy(max_concurrent_browser_sessions=1),
        poll_interval_seconds=0.01,
    )

    trace = await _drive(limiter, count=2)

    occupied = [entry for entry in trace if entry.startswith("enter")]
    assert occupied == ["enter:0:1", "enter:1:1"], (
        "the second session must not be admitted while the first is open"
    )
    assert limiter.waits == 1
    assert limiter.peak_in_flight == 1


async def test_a_configured_cap_of_two_admits_two_sessions_at_once() -> None:
    limiter = BrowserSessionLimiter(
        InMemoryCounterStore(),
        policy=LimitPolicy(max_concurrent_browser_sessions=2),
        poll_interval_seconds=0.01,
    )

    trace = await _drive(limiter, count=2)

    assert [entry for entry in trace if entry.startswith("enter")] == [
        "enter:0:1",
        "enter:1:2",
    ]
    assert limiter.waits == 0
    assert limiter.peak_in_flight == 2


async def test_a_session_is_released_even_when_the_body_raises() -> None:
    limiter = BrowserSessionLimiter(
        InMemoryCounterStore(),
        policy=LimitPolicy(max_concurrent_browser_sessions=1),
        poll_interval_seconds=0.01,
    )

    with pytest.raises(RuntimeError):
        async with limiter.hold():
            raise RuntimeError("the page exploded")

    async with limiter.hold():
        assert limiter.in_flight == 1
    assert limiter.in_flight == 0


async def test_a_waiting_session_is_refused_rather_than_waiting_forever() -> None:
    limiter = BrowserSessionLimiter(
        InMemoryCounterStore(),
        policy=LimitPolicy(max_concurrent_browser_sessions=1),
        poll_interval_seconds=0.01,
        acquire_timeout_seconds=0.05,
    )

    async with limiter.hold():
        with pytest.raises(BlockedError) as refused:
            async with limiter.hold():
                pass  # pragma: no cover - never reached

    assert refused.value.details["max_concurrent_browser_sessions"] == 1
    assert limiter.rejections == 1


async def test_the_cap_comes_from_the_policy_not_from_the_limiter() -> None:
    store = InMemoryCounterStore()
    for cap in (1, 3):
        limiter = BrowserSessionLimiter(
            store,
            policy=LimitPolicy(max_concurrent_browser_sessions=cap),
            poll_interval_seconds=0.01,
        )
        assert limiter.capacity == cap


# ---------------------------------------------------------------------------
# Daily application quota
# ---------------------------------------------------------------------------


async def test_the_daily_quota_refuses_the_application_past_the_configured_limit() -> (
    None
):
    quota = DailyApplicationQuota(
        InMemoryCounterStore(),
        policy=LimitPolicy(max_applications_per_day=2),
    )

    assert await quota.consume(CANDIDATE_ID) == 1
    assert await quota.consume(CANDIDATE_ID) == 2
    with pytest.raises(BlockedError) as refused:
        await quota.consume(CANDIDATE_ID)

    assert refused.value.details["max_applications_per_day"] == 2
    assert refused.value.details["used"] == 3
    assert refused.value.rule == "max_applications_per_day"


async def test_the_quota_counts_each_candidate_separately() -> None:
    quota = DailyApplicationQuota(
        InMemoryCounterStore(),
        policy=LimitPolicy(max_applications_per_day=1),
    )

    assert await quota.consume(CANDIDATE_ID) == 1
    assert await quota.consume(CandidateId("candidate-2")) == 1
    with pytest.raises(BlockedError):
        await quota.consume(CANDIDATE_ID)


async def test_an_unconfigured_daily_quota_refuses_nobody() -> None:
    quota = DailyApplicationQuota(
        InMemoryCounterStore(),
        policy=LimitPolicy(max_applications_per_day=None),
    )
    for _ in range(5):
        assert await quota.consume(CANDIDATE_ID) == 1


async def test_the_quota_window_is_the_utc_day_and_expires_with_it() -> None:
    clock = _FrozenClock(datetime(2024, 6, 1, 23, 59, tzinfo=UTC))
    store = InMemoryCounterStore()
    quota = DailyApplicationQuota(
        store, policy=LimitPolicy(max_applications_per_day=1), clock=clock
    )

    assert await quota.consume(CANDIDATE_ID) == 1
    with pytest.raises(BlockedError):
        await quota.consume(CANDIDATE_ID)

    clock.advance_seconds(120)
    assert await quota.consume(CANDIDATE_ID) == 1, "a new UTC day is a new budget"
    # `keys()` returns a list, not a dict view, so `in store` is not equivalent.
    assert "job-agent:quota:applications:candidate-1:2024-06-02" in store.keys()  # noqa: SIM118
    # 00:01 on 2024-06-02, so the window expires 86,340s later.
    assert store.ttl_of("job-agent:quota:applications:candidate-1:2024-06-02") == 86_340


async def test_a_consumed_quota_slot_can_be_given_back() -> None:
    quota = DailyApplicationQuota(
        InMemoryCounterStore(),
        policy=LimitPolicy(max_applications_per_day=1),
    )
    assert await quota.consume(CANDIDATE_ID) == 1
    await quota.release(CANDIDATE_ID)
    assert await quota.consume(CANDIDATE_ID) == 1, (
        "the returned slot is spendable again"
    )


# ---------------------------------------------------------------------------
# Per-host rate limit
# ---------------------------------------------------------------------------


async def test_a_host_is_paced_at_the_configured_rate() -> None:
    limiter = HostRateLimiter(
        InMemoryCounterStore(),
        policy=LimitPolicy(rate_limit_per_host_rps=20.0),
    )

    first = await limiter.wait("ats.example")
    paced = await limiter.wait("ats.example")

    assert first == 0.0, "the first request to a host is never paced"
    assert paced > 0.0, "the second request to one host must be paced"
    assert limiter.paced == 1, "exactly one caller had to wait"
    assert paced <= limiter.interval_seconds + 1e-9, (
        "the pacing is at most one interval"
    )


async def test_a_higher_configured_rate_paces_less() -> None:
    slow = HostRateLimiter(
        InMemoryCounterStore(),
        policy=LimitPolicy(rate_limit_per_host_rps=4.0),
    )
    fast = HostRateLimiter(
        InMemoryCounterStore(),
        policy=LimitPolicy(rate_limit_per_host_rps=400.0),
    )

    assert slow.interval_seconds == pytest.approx(0.25)
    assert fast.interval_seconds == pytest.approx(0.0025)


async def test_different_hosts_are_paced_independently() -> None:
    limiter = HostRateLimiter(
        InMemoryCounterStore(),
        policy=LimitPolicy(rate_limit_per_host_rps=4.0),
    )

    started = time.monotonic()
    await asyncio.gather(limiter.wait("a.example"), limiter.wait("b.example"))
    elapsed = time.monotonic() - started

    assert elapsed < 0.2, "one host's pacing must not delay another host"
    assert limiter.paced == 0


class _FrozenClock:
    """A clock a test moves by hand, so the UTC-day boundary is exact."""

    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now

    def advance_seconds(self, seconds: int) -> None:
        self._now += timedelta(seconds=seconds)
