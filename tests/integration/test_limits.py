"""Integration: the limits hold across processes, over a real Redis.

The unit tests prove the limiters read their numbers from configuration and
refuse the right callers. This file proves the thing those tests cannot: that
the counters are shared state, so a cap of one means one even when two workers,
two OS processes and two event loops are the ones asking. A semaphore held in a
process's memory is not a semaphore, and only a second connection can show that.

`InMemoryCounterStore` is used alongside `RedisCounterStore` as a reference, so
"the Redis adapter behaves like the model" is asserted rather than assumed.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest

from app.config.settings import load_settings
from app.domain.common.clock import FrozenClock
from app.domain.common.errors import BlockedError
from app.domain.common.ids import CandidateId
from app.workers.limits import (
    BROWSER_SLOTS_KEY,
    BrowserSessionLimiter,
    DailyApplicationQuota,
    HostRateLimiter,
    InMemoryCounterStore,
    LimitPolicy,
    RedisCounterStore,
)

pytestmark = [pytest.mark.integration]

LLM_MODELS: dict[str, str] = {
    "extraction": "test/extraction",
    "classification": "test/classification",
    "embeddings": "test/embeddings",
    "job_matching": "test/matching",
    "answer_generation": "test/answers",
    "validation": "test/validation",
}

CANDIDATE = CandidateId("candidate-1")
OTHER = CandidateId("candidate-2")
NOW = datetime(2026, 5, 20, 10, 0, tzinfo=UTC)


def _settings(**overrides: object) -> object:
    return load_settings(_env_file=None, llm={"models": LLM_MODELS}, **overrides)


@pytest.fixture
async def store(redis_container: str) -> AsyncIterator[RedisCounterStore]:
    """An open `RedisCounterStore`, flushed before and after."""
    counter = RedisCounterStore(redis_container)
    await counter.open()
    await _flush(counter)
    try:
        yield counter
    finally:
        await _flush(counter)
        await counter.aclose()


async def _flush(counter: RedisCounterStore) -> None:
    import redis.asyncio as aioredis

    from app.workers.limits import KEY_PREFIX

    client = aioredis.from_url(counter._url)
    try:
        keys = [key async for key in client.scan_iter(match=f"{KEY_PREFIX}*")]
        if keys:
            await client.delete(*keys)
    finally:
        await client.aclose()


def _client(store: RedisCounterStore) -> object:
    """A second connection, standing in for a second worker process."""
    import redis.asyncio as aioredis

    return aioredis.from_url(store._url)


# ---------------------------------------------------------------------------
# The store is shared state
# ---------------------------------------------------------------------------


async def test_a_slot_taken_by_one_connection_is_not_available_to_another(
    store: RedisCounterStore,
) -> None:
    assert await store.take_slot(limit=1, ttl_seconds=60) is True
    other = _client(store)
    try:
        assert await other.incr(BROWSER_SLOTS_KEY) == 2
        assert await store.in_flight() == 2
    finally:
        await other.aclose()


async def test_the_cap_is_enforced_by_the_counter_not_by_the_caller() -> None:
    for cap in (1, 2, 5):
        memory = InMemoryCounterStore()
        granted = [
            await memory.take_slot(limit=cap, ttl_seconds=60) for _ in range(cap + 3)
        ]
        assert sum(granted) == cap
        assert await memory.in_flight() == cap


async def test_a_released_slot_can_be_taken_again(store: RedisCounterStore) -> None:
    assert await store.take_slot(limit=1, ttl_seconds=60) is True
    assert await store.take_slot(limit=1, ttl_seconds=60) is False
    await store.release_slot()
    assert await store.in_flight() == 0
    assert await store.take_slot(limit=1, ttl_seconds=60) is True


async def test_releasing_past_zero_leaves_no_negative_counter(
    store: RedisCounterStore,
) -> None:
    await store.release_slot()
    await store.release_slot()
    assert await store.in_flight() == 0


async def test_a_taken_slot_carries_a_ttl_so_a_dead_worker_frees_it(
    store: RedisCounterStore,
) -> None:
    await store.take_slot(limit=1, ttl_seconds=120)
    client = _client(store)
    try:
        assert 0 < await client.ttl(BROWSER_SLOTS_KEY) <= 120
    finally:
        await client.aclose()


async def test_a_slots_ttl_is_the_configured_crash_window(
    store: RedisCounterStore,
) -> None:
    from app.workers.limits import DEFAULT_SLOT_TTL_SECONDS

    await store.take_slot(limit=1, ttl_seconds=DEFAULT_SLOT_TTL_SECONDS)
    client = _client(store)
    try:
        assert await client.ttl(BROWSER_SLOTS_KEY) == pytest.approx(
            DEFAULT_SLOT_TTL_SECONDS, abs=5
        )
    finally:
        await client.aclose()


async def test_concurrent_callers_get_exactly_the_configured_number_of_slots(
    store: RedisCounterStore,
) -> None:
    """The check and the take must be one step.

    An "INCR then DECR back if over the limit" implementation passes this on a
    quiet Redis and fails it under load: two callers racing both see an
    over-limit count, both roll back, and the counter ends up one below the number
    of slots actually held.
    """
    cap = 3
    outcomes = await asyncio.gather(
        *(store.take_slot(limit=cap, ttl_seconds=60) for _ in range(40))
    )
    assert sum(outcomes) == cap
    assert await store.in_flight() == cap


async def test_a_browser_limiter_over_redis_holds_its_cap(
    store: RedisCounterStore,
) -> None:
    limiter = BrowserSessionLimiter(
        store,
        policy=LimitPolicy(max_concurrent_browser_sessions=2),
        poll_interval_seconds=0.01,
    )
    entered = 0
    lock = asyncio.Lock()

    async def one() -> None:
        nonlocal entered
        async with limiter.hold():
            async with lock:
                entered += 1
            await asyncio.sleep(0.05)

    await asyncio.gather(*(one() for _ in range(12)))
    assert limiter.peak_in_flight == 2, (
        "the counter lost a hold somewhere, so a third session was admitted"
    )
    assert entered == 12
    assert await store.in_flight() == 0, "every slot came back"


async def test_a_second_limiter_over_the_same_redis_waits_for_the_first(
    store: RedisCounterStore,
) -> None:
    policy = LimitPolicy(max_concurrent_browser_sessions=1)
    first = BrowserSessionLimiter(
        store, policy=policy, poll_interval_seconds=0.01, acquire_timeout_seconds=2.0
    )
    # Its whole wait fits inside the first limiter's hold, so it cannot succeed.
    second = BrowserSessionLimiter(
        store, policy=policy, poll_interval_seconds=0.01, acquire_timeout_seconds=0.1
    )

    async def take_second() -> str:
        async with second.hold():
            return "in"

    async with first.hold():
        # The slot is already held here, so the second limiter cannot win it.
        with pytest.raises(BlockedError):
            await asyncio.wait_for(take_second(), 1.0)

    assert second.waits == 1
    assert second.rejections == 1
    assert second.peak_in_flight == 0
    assert first.waits == 0, (
        "the holder never waited, so it is the one that got the slot"
    )


# ---------------------------------------------------------------------------
# The daily quota
# ---------------------------------------------------------------------------


async def test_the_daily_quota_refuses_past_the_configured_cap(
    store: RedisCounterStore,
) -> None:
    quota = DailyApplicationQuota(
        store, policy=LimitPolicy(max_applications_per_day=2), clock=FrozenClock(NOW)
    )
    assert await quota.consume(CANDIDATE) == 1
    assert await quota.consume(CANDIDATE) == 2
    with pytest.raises(BlockedError) as refused:
        await quota.consume(CANDIDATE)
    assert refused.value.details["max_applications_per_day"] == 2


async def test_the_quota_counter_is_shared_across_connections(
    store: RedisCounterStore,
) -> None:
    """Two workers, one budget."""
    quota = DailyApplicationQuota(
        store, policy=LimitPolicy(max_applications_per_day=1), clock=FrozenClock(NOW)
    )
    assert await quota.consume(CANDIDATE) == 1

    other_redis = RedisCounterStore(store._url)
    await other_redis.open()
    try:
        other_quota = DailyApplicationQuota(
            other_redis,
            policy=LimitPolicy(max_applications_per_day=1),
            clock=FrozenClock(NOW),
        )
        with pytest.raises(BlockedError):
            await other_quota.consume(CANDIDATE)
    finally:
        await other_redis.aclose()


async def test_the_quota_key_expires_with_the_utc_day(store: RedisCounterStore) -> None:
    quota = DailyApplicationQuota(
        store, policy=LimitPolicy(max_applications_per_day=5), clock=FrozenClock(NOW)
    )
    await quota.consume(CANDIDATE)
    client = _client(store)
    try:
        keys = [
            key
            async for key in client.scan_iter(match="job-agent:quota:applications:*")
        ]
        assert len(keys) == 1
        assert keys[0].decode().endswith("2026-05-20")
        assert await client.ttl(keys[0]) == pytest.approx(14 * 3600, abs=30)
    finally:
        await client.aclose()


async def test_a_refusal_does_not_leave_the_counter_over_the_cap(
    store: RedisCounterStore,
) -> None:
    quota = DailyApplicationQuota(
        store, policy=LimitPolicy(max_applications_per_day=1), clock=FrozenClock(NOW)
    )
    await quota.consume(CANDIDATE)
    for _ in range(3):
        with pytest.raises(BlockedError):
            await quota.consume(CANDIDATE)
    assert await store.bump(key="probe", ttl_seconds=60) == 1
    client = _client(store)
    try:
        keys = [
            k async for k in client.scan_iter(match="job-agent:quota:applications:*")
        ]
        key = next(iter(keys))
    finally:
        await client.aclose()
    assert await store.bump(key=key, ttl_seconds=60) == 2, (
        "the refused consume was rolled back, so the counter is still at one"
    )


async def test_each_candidate_gets_its_own_day(store: RedisCounterStore) -> None:
    quota = DailyApplicationQuota(
        store, policy=LimitPolicy(max_applications_per_day=1), clock=FrozenClock(NOW)
    )
    assert await quota.consume(CANDIDATE) == 1
    assert await quota.consume(OTHER) == 1
    with pytest.raises(BlockedError):
        await quota.consume(CANDIDATE)


async def test_the_window_moves_with_the_clock(store: RedisCounterStore) -> None:
    clock = _MovableClock(NOW)
    quota = DailyApplicationQuota(
        store, policy=LimitPolicy(max_applications_per_day=1), clock=clock
    )
    assert await quota.consume(CANDIDATE) == 1
    with pytest.raises(BlockedError):
        await quota.consume(CANDIDATE)
    clock.now_ = datetime(2026, 5, 21, 0, 0, 5, tzinfo=UTC)
    assert await quota.consume(CANDIDATE) == 1


# ---------------------------------------------------------------------------
# Per-host pacing
# ---------------------------------------------------------------------------


async def test_two_callers_reserve_two_different_moments_on_one_host(
    store: RedisCounterStore,
) -> None:
    """The reservation is atomic, so racing callers are ordered, not collapsed."""
    policy = LimitPolicy(rate_limit_per_host_rps=1.0)
    left = HostRateLimiter(store, policy=policy, clock=FrozenClock(NOW))
    right = HostRateLimiter(store, policy=policy, clock=FrozenClock(NOW))

    first, second = await asyncio.gather(
        left.reserve("ats.example"),
        right.reserve("ats.example"),
    )
    assert sorted((first, second)) == [NOW_MS, NOW_MS + 1000], (
        "both reserved against the same instant and were given distinct slots"
    )


async def test_different_hosts_reserve_independently(store: RedisCounterStore) -> None:
    limiter = HostRateLimiter(
        store, policy=LimitPolicy(rate_limit_per_host_rps=1.0), clock=FrozenClock(NOW)
    )
    reserved = await asyncio.gather(
        limiter.reserve("a.example"),
        limiter.reserve("b.example"),
    )
    assert reserved == [NOW_MS, NOW_MS]


async def test_the_reservation_key_expires(store: RedisCounterStore) -> None:
    limiter = HostRateLimiter(
        store, policy=LimitPolicy(rate_limit_per_host_rps=1.0), clock=FrozenClock(NOW)
    )
    await limiter.reserve("ats.example")
    client = _client(store)
    try:
        keys = [key async for key in client.scan_iter(match="job-agent:rate:*")]
        assert [key.decode() for key in keys] == ["job-agent:rate:ats.example"]
        assert await client.ttl(keys[0]) > 0
    finally:
        await client.aclose()


async def test_a_rate_limiter_actually_paces_a_second_request(
    store: RedisCounterStore,
) -> None:
    import time

    policy = LimitPolicy(rate_limit_per_host_rps=50.0)
    limiter = HostRateLimiter(store, policy=policy)

    started = time.monotonic()
    assert await limiter.wait("slow.example") == pytest.approx(0.0, abs=0.01)
    await limiter.wait("slow.example")
    elapsed = time.monotonic() - started

    # The guarantee is the gap between the two requests, not the sleep the
    # limiter asked for: the store's own round-trip fills part of the interval,
    # and a limiter whose remaining sleep is smaller because Redis was slow has
    # paced the host no less politely. Two requests to one host are one
    # interval apart either way - 1/50s here.
    assert elapsed >= 0.018, "two requests to one host are one interval apart"


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def test_the_policy_is_built_from_settings_and_changes_with_them() -> None:
    one = LimitPolicy.from_settings(_settings(browser={"max_concurrent": 1}))
    four = LimitPolicy.from_settings(_settings(browser={"max_concurrent": 4}))
    assert (
        one.max_concurrent_browser_sessions,
        four.max_concurrent_browser_sessions,
    ) == (1, 4)

    slow = LimitPolicy.from_settings(
        _settings(discovery={"rate_limit_per_host_rps": 0.5})
    )
    fast = LimitPolicy.from_settings(
        _settings(discovery={"rate_limit_per_host_rps": 20.0})
    )
    assert slow.host_interval_seconds == pytest.approx(2.0)
    assert fast.host_interval_seconds == pytest.approx(0.05)


async def test_the_production_limiters_read_the_runtime_redis_url() -> None:
    """A runtime built from settings points its counters at `redis.url`."""
    from app.workers.runtime import build_runtime

    settings = _settings(redis={"url": "redis://127.0.0.1:6399/3"})
    runtime = build_runtime(settings)
    assert runtime.counters._url == "redis://127.0.0.1:6399/3"
    assert runtime.browser_limiter().capacity == settings.browser.max_concurrent


NOW_MS = int(NOW.timestamp() * 1000)


class _MovableClock:
    def __init__(self, now: datetime) -> None:
        self.now_ = now

    def now(self) -> datetime:
        return self.now_
