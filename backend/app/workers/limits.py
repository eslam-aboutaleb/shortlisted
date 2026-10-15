"""Concurrency, daily and per-host limits for the workers (spec §52).

Three limits, all configuration:

* **Browser sessions.** Two concurrent application runs would drive the same
  browser profile against the same vendor, which is exactly the bot-like
  behaviour the compliance policy forbids. The cap is
  `BrowserSettings.max_concurrent`, and a task that cannot get a slot waits for
  one and is refused if none arrives.
* **Daily applications.** A candidate's daily budget is spent by *starting*
  applications, so the counter is consumed before the work and given back when
  the work never started. Exhausting it is a `BlockedError`: the taxonomy calls
  that class "refused by policy: budget", and it is never retryable.
* **Per-host pacing.** `DiscoverySettings.rate_limit_per_host_rps` is the
  politeness floor every adapter owes a host. The reservation is atomic, so two
  workers cannot both decide they were first.

**Counters live in Redis so the limits hold across processes.** The `CounterStore`
protocol is the seam: `RedisCounterStore` is the real one, `InMemoryCounterStore`
is the unit-test double, and both answer the same questions. No Redis client is
constructed at import time — a module-level `Redis(...)` would make importing a
worker module require a running broker, and CI runs unit tests without one.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Protocol, cast, runtime_checkable

from app.config.settings import Settings
from app.domain.common.clock import Clock, SystemClock
from app.domain.common.errors import BlockedError, PermanentError
from app.domain.common.ids import CandidateId

#: Every key this module writes is namespaced, so a shared Redis instance never
#: collides with the broker, the result backend or the event bus.
KEY_PREFIX: Final[str] = "job-agent:"

#: The key under which the browser-session counter lives. One counter for the
#: whole deployment: the limit is "how many browsers at once", not per queue.
BROWSER_SLOTS_KEY: Final[str] = f"{KEY_PREFIX}limits:browser-sessions"

#: Ceiling on how long a waiting task polls for a slot. Not policy — a value
#: that would make an operator's configured cap unreachable is a defect — but
#: the reason the wait loop always terminates.
DEFAULT_ACQUIRE_TIMEOUT_SECONDS: Final[float] = 300.0

#: How often a waiting task re-checks. Polling rather than blocking on a Redis
#: notification: the counter is a single integer, and a `BLPOP` protocol would
#: need its own keyspace and its own failure modes for no gain at this scale.
DEFAULT_POLL_INTERVAL_SECONDS: Final[float] = 0.25

#: Redis TTL for a counter whose owner may have died mid-slot. Without it a
#: crashed worker would hold a browser slot until the key expired on its own,
#: which is never.
DEFAULT_SLOT_TTL_SECONDS: Final[int] = 900

_QUOTA_RULE: Final[str] = "max_applications_per_day"
_SLOT_RULE: Final[str] = "max_concurrent_browser_sessions"


# ---------------------------------------------------------------------------
# Policy
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LimitPolicy:
    """The three numbers the limiters enforce.

    `max_applications_per_day` is `None` when no setting declares it, and an
    unset quota refuses nobody. It is deliberately *not* a default number: a
    cap nobody configured would be a hard-coded business rule, and the only
    honest alternative to a configured cap is no cap.
    """

    max_concurrent_browser_sessions: int = 1
    max_applications_per_day: int | None = None
    rate_limit_per_host_rps: float = 1.0

    @classmethod
    def from_settings(cls, settings: Settings) -> LimitPolicy:
        """Read the policy out of configuration.

        The daily cap is read through a typed lookup rather than a direct
        attribute, because `Settings` does not declare
        `discovery.max_applications_per_day` yet; when the field lands this
        lookup resolves to it unchanged and nothing else has to move. The
        browser cap is `browser.max_concurrent`, which is the same quantity
        under the name the rest of the tree already uses.
        """
        daily = cast("int | None", getattr(settings.discovery, "max_applications_per_day", None))
        if daily is not None and daily < 0:
            raise PermanentError(
                "the daily application quota cannot be negative",
                details={"max_applications_per_day": daily},
            )
        return cls(
            max_concurrent_browser_sessions=settings.browser.max_concurrent,
            max_applications_per_day=daily,
            rate_limit_per_host_rps=settings.discovery.rate_limit_per_host_rps,
        )

    @property
    def host_interval_seconds(self) -> float:
        """The minimum gap between two requests to one host."""
        return 1.0 / self.rate_limit_per_host_rps


# ---------------------------------------------------------------------------
# Counter store
# ---------------------------------------------------------------------------


@runtime_checkable
class CounterStore(Protocol):
    """The Redis verbs the limiters need, and nothing else.

    Narrow on purpose: a limiter that could reach into Redis directly would
    have to be tested against a live server, and the interesting behaviour —
    who is admitted, who waits, who is refused — is all above this line.
    """

    async def take_slot(self, *, limit: int, ttl_seconds: int) -> bool:
        """Take one of `limit` slots, or report that none is free."""
        ...

    async def release_slot(self) -> None:
        """Give back one slot. Never drives the counter below zero."""
        ...

    async def in_flight(self) -> int:
        """How many slots are currently taken."""
        ...

    async def bump(self, *, key: str, ttl_seconds: int) -> int:
        """Increment a counter and return its new value."""
        ...

    async def decrement(self, *, key: str) -> int:
        """Decrement a counter and return its new value."""
        ...

    async def reserve_moment(
        self, *, key: str, now_ms: int, interval_ms: int, ttl_seconds: int
    ) -> int:
        """Atomically reserve the earliest moment a request may run.

        Returns the reserved timestamp in milliseconds. Two workers racing for
        one host get two different timestamps `interval_ms` apart, which is the
        only thing that makes the pacing a limit rather than a suggestion.
        """
        ...


#: One atomic take: read the count, take a slot only if one is free, then set the
#: TTL. The naive "INCR, and DECR back if over the limit" loses a hold whenever two
#: callers race — the first to roll back leaves the counter one below the number of
#: slots actually held, and the next caller walks straight in. Redis runs a script
#: atomically, so the check and the take cannot be separated.
_TAKE_SLOT_LUA: Final[str] = """
local current = tonumber(redis.call('GET', KEYS[1]) or '0')
if current >= tonumber(ARGV[1]) then
  return 0
end
redis.call('INCR', KEYS[1])
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
return 1
"""

#: One atomic increment and expiry, so a counter never exists without the window
#: that bounds it.
_BUMP_LUA: Final[str] = """
local value = redis.call('INCR', KEYS[1])
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1]))
return value
"""

#: One atomic release, which also deletes the key at zero rather than leaving a
#: negative count for the next caller to reason about.
_RELEASE_SLOT_LUA: Final[str] = """
local remaining = redis.call('DECR', KEYS[1])
if remaining <= 0 then
  redis.call('DEL', KEYS[1])
  return 0
end
return remaining
"""

#: One atomic reservation: read the last reserved moment, push it forward by one
#: interval, store it. Redis runs a script atomically, so no `GET`/`SET` race can
#: hand the same slot to two workers.
_RESERVE_LUA: Final[str] = """
local last = redis.call('GET', KEYS[1])
local now = tonumber(ARGV[1])
local interval = tonumber(ARGV[2])
local earliest = now
if last then
  local candidate = tonumber(last) + interval
  if candidate > earliest then
    earliest = candidate
  end
end
redis.call('SET', KEYS[1], tostring(earliest), 'EX', tonumber(ARGV[3]))
return earliest
"""


class RedisCounterStore:
    """The production counter store, over `redis.asyncio`.

    The client is created by `open()` and closed by `aclose()`, never in
    `__init__`, so importing this module — and therefore importing any worker
    module — connects to nothing.
    """

    def __init__(self, url: str) -> None:
        self._url = url
        self._client: Any | None = None
        self._script: Any | None = None
        self._take: Any | None = None
        self._release: Any | None = None
        self._bump: Any | None = None

    async def open(self) -> RedisCounterStore:
        """Build the client. Called once, from the worker process."""
        if self._client is None:
            import redis.asyncio as aioredis

            self._client = aioredis.from_url(self._url)
        return self

    async def aclose(self) -> None:
        """Release the connection."""
        client = self._client
        self._client = None
        self._script = None
        self._take = None
        self._release = None
        self._bump = None
        if client is not None:
            with contextlib.suppress(Exception):
                await client.aclose()

    def _require(self) -> Any:
        if self._client is None:
            raise PermanentError(
                "the redis counter store was used before it was opened",
                details={"url": self._url},
            )
        return self._client

    async def take_slot(self, *, limit: int, ttl_seconds: int) -> bool:
        client = self._require()
        if self._take is None:
            self._take = client.register_script(_TAKE_SLOT_LUA)
        taken = await self._take(keys=[BROWSER_SLOTS_KEY], args=[limit, ttl_seconds], client=client)
        return int(taken) == 1

    async def release_slot(self) -> None:
        client = self._require()
        if self._release is None:
            self._release = client.register_script(_RELEASE_SLOT_LUA)
        await self._release(keys=[BROWSER_SLOTS_KEY], client=client)

    async def in_flight(self) -> int:
        client = self._require()
        raw = await client.get(BROWSER_SLOTS_KEY)
        return 0 if raw is None else int(raw)

    async def bump(self, *, key: str, ttl_seconds: int) -> int:
        client = self._require()
        # One script, so the TTL cannot be set by a caller whose increment lost
        # the race and then refresh a window the counter never entered.
        if self._bump is None:
            self._bump = client.register_script(_BUMP_LUA)
        value = await self._bump(keys=[key], args=[ttl_seconds], client=client)
        return int(value)

    async def decrement(self, *, key: str) -> int:
        client = self._require()
        value = await client.decr(key)
        if value <= 0:
            await client.delete(key)
            return 0
        return int(value)

    async def reserve_moment(
        self, *, key: str, now_ms: int, interval_ms: int, ttl_seconds: int
    ) -> int:
        client = self._require()
        if self._script is None:
            self._script = client.register_script(_RESERVE_LUA)
        reserved = await self._script(
            keys=[key], args=[now_ms, interval_ms, ttl_seconds], client=client
        )
        return int(reserved)


class InMemoryCounterStore:
    """The same verbs, in one process. The unit suite's counter store.

    Also the store the integration test compares `RedisCounterStore` against,
    so "the Redis adapter behaves like the reference" is a checkable claim.
    """

    def __init__(self) -> None:
        self._values: dict[str, int] = {}
        self._ttls: dict[str, int] = {}
        self._lock = asyncio.Lock()

    def keys(self) -> list[str]:
        """Every key that currently holds a value."""
        return sorted(self._values)

    def ttl_of(self, key: str) -> int:
        """The TTL a key was last given."""
        return self._ttls.get(key, 0)

    async def take_slot(self, *, limit: int, ttl_seconds: int) -> bool:
        async with self._lock:
            taken = self._values.get(BROWSER_SLOTS_KEY, 0) + 1
            if taken > limit:
                return False
            self._values[BROWSER_SLOTS_KEY] = taken
            self._ttls[BROWSER_SLOTS_KEY] = ttl_seconds
            return True

    async def release_slot(self) -> None:
        async with self._lock:
            remaining = self._values.get(BROWSER_SLOTS_KEY, 0) - 1
            if remaining <= 0:
                self._values.pop(BROWSER_SLOTS_KEY, None)
                self._ttls.pop(BROWSER_SLOTS_KEY, None)
            else:
                self._values[BROWSER_SLOTS_KEY] = remaining

    async def in_flight(self) -> int:
        async with self._lock:
            return self._values.get(BROWSER_SLOTS_KEY, 0)

    async def bump(self, *, key: str, ttl_seconds: int) -> int:
        async with self._lock:
            self._values[key] = self._values.get(key, 0) + 1
            self._ttls[key] = ttl_seconds
            return self._values[key]

    async def decrement(self, *, key: str) -> int:
        async with self._lock:
            remaining = self._values.get(key, 0) - 1
            if remaining <= 0:
                self._values.pop(key, None)
                self._ttls.pop(key, None)
                return 0
            self._values[key] = remaining
            return remaining

    async def reserve_moment(
        self, *, key: str, now_ms: int, interval_ms: int, ttl_seconds: int
    ) -> int:
        async with self._lock:
            last = self._values.get(key)
            earliest = now_ms
            if last is not None and last + interval_ms > earliest:
                earliest = last + interval_ms
            self._values[key] = earliest
            self._ttls[key] = ttl_seconds
            return earliest


# ---------------------------------------------------------------------------
# Browser session concurrency
# ---------------------------------------------------------------------------


class BrowserSessionLimiter:
    """At most `max_concurrent_browser_sessions` sessions at a time.

    Refusing immediately would be wrong — the second of two queued applications
    is usually waiting behind the first, not competing with it — so a task waits
    for a slot and is refused only when the wait times out.
    """

    def __init__(
        self,
        store: CounterStore,
        *,
        policy: LimitPolicy,
        acquire_timeout_seconds: float = DEFAULT_ACQUIRE_TIMEOUT_SECONDS,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
        clock: Clock | None = None,
    ) -> None:
        self._store = store
        self._policy = policy
        self._timeout = acquire_timeout_seconds
        self._poll = poll_interval_seconds
        self._clock = clock or SystemClock()
        self._local = 0
        self._waits = 0
        self._rejections = 0
        self._peak = 0

    @property
    def capacity(self) -> int:
        """The configured cap. Read from the policy, never from a constant."""
        return self._policy.max_concurrent_browser_sessions

    @property
    def in_flight(self) -> int:
        """How many sessions this process holds. Reporting only."""
        return self._local

    @property
    def peak_in_flight(self) -> int:
        """The high-water mark, which is how a test proves the cap held."""
        return self._peak

    @property
    def waits(self) -> int:
        """How many times a caller had to wait for a slot."""
        return self._waits

    @property
    def rejections(self) -> int:
        """How many callers gave up waiting."""
        return self._rejections

    @contextlib.asynccontextmanager
    async def hold(self) -> AsyncIterator[None]:
        """Hold one browser slot for the duration of the block."""
        await self._acquire()
        try:
            self._local += 1
            self._peak = max(self._peak, self._local)
            yield
        finally:
            self._local -= 1
            await self._store.release_slot()

    async def _acquire(self) -> None:
        waited = False
        deadline = self._deadline()
        while True:
            if await self._store.take_slot(
                limit=self.capacity, ttl_seconds=DEFAULT_SLOT_TTL_SECONDS
            ):
                return
            if not waited:
                waited = True
                self._waits += 1
            if self._expired(deadline):
                self._rejections += 1
                raise BlockedError(
                    "no browser session became available, so this run was refused",
                    details={
                        "max_concurrent_browser_sessions": self.capacity,
                        "waited_seconds": self._timeout,
                    },
                    rule=_SLOT_RULE,
                )
            await asyncio.sleep(self._poll)

    def _deadline(self) -> float:
        return self._monotonic() + self._timeout

    def _expired(self, deadline: float) -> bool:
        return self._monotonic() >= deadline

    @staticmethod
    def _monotonic() -> float:
        return time.monotonic()


# ---------------------------------------------------------------------------
# Daily application quota
# ---------------------------------------------------------------------------


class DailyApplicationQuota:
    """How many applications one candidate may start in one UTC day.

    A UTC day rather than a rolling 24 hours: the count an operator reads in a
    log has to match the count they can see on a calendar, and a quota that
    resets at an arbitrary offset reads as a bug.
    """

    def __init__(
        self,
        store: CounterStore,
        *,
        policy: LimitPolicy,
        clock: Clock | None = None,
    ) -> None:
        self._store = store
        self._policy = policy
        self._clock = clock or SystemClock()

    @property
    def limit(self) -> int | None:
        """The configured cap, or `None` when no setting declares one."""
        return self._policy.max_applications_per_day

    async def consume(self, candidate_id: CandidateId) -> int:
        """Spend one application, or refuse the run.

        Returns the slot number spent. Raises `BlockedError` when the day is
        already spent, which the taxonomy classifies as a budget refusal and no
        caller may retry.
        """
        cap = self.limit
        if cap is None:
            return 1
        window = self._window(candidate_id)
        used = await self._store.bump(key=window, ttl_seconds=_seconds_until_midnight(self._clock))
        if used > cap:
            await self._store.decrement(key=window)
            raise BlockedError(
                "the daily application limit is reached",
                details={
                    "max_applications_per_day": cap,
                    "used": used,
                    "candidate_id": str(candidate_id),
                    "window": window.rsplit(":", 1)[-1],
                },
                rule=_QUOTA_RULE,
            )
        return used

    async def release(self, candidate_id: CandidateId) -> None:
        """Give a slot back when the run never actually started."""
        if self.limit is None:
            return
        await self._store.decrement(key=self._window(candidate_id))

    def _window(self, candidate_id: CandidateId) -> str:
        day = self._clock.now().astimezone(UTC).date().isoformat()
        return f"{KEY_PREFIX}quota:applications:{candidate_id}:{day}"


def _seconds_until_midnight(clock: Clock) -> int:
    """Seconds until the next UTC midnight, at least one."""
    now = clock.now().astimezone(UTC)
    midnight = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), tzinfo=UTC)
    return max(int((midnight - now).total_seconds()), 1)


# ---------------------------------------------------------------------------
# Per-host pacing
# ---------------------------------------------------------------------------


class HostRateLimiter:
    """The minimum gap between two requests to one host.

    The gap is `1 / rate_limit_per_host_rps` and nothing else, so the configured
    rate *is* the behaviour: a deployment that configures 0.5 rps is paced at
    one request every two seconds, which is what a slow, rate-limiting host
    needs.
    """

    def __init__(
        self,
        store: CounterStore,
        *,
        policy: LimitPolicy,
        clock: Clock | None = None,
        sleeper: Any | None = None,
    ) -> None:
        self._store = store
        self._policy = policy
        self._clock = clock or SystemClock()
        self._sleep = sleeper if sleeper is not None else asyncio.sleep
        self._paced = 0

    @property
    def interval_seconds(self) -> float:
        """The gap this limiter enforces."""
        return self._policy.host_interval_seconds

    @property
    def paced(self) -> int:
        """How many callers had to wait."""
        return self._paced

    async def reserve(self, host: str, *, now_ms: int | None = None) -> int:
        """Reserve this caller's moment on `host`, in epoch milliseconds.

        Separate from `wait` so a caller that needs the moment rather than the
        pause — a batch that wants to know its own schedule — can have it, and so
        the reservation can be asserted without sleeping through one.

        `now_ms` is read once, here, unless the caller already has one: `wait`
        reads the clock and then asks for the reservation, and two reads that
        straddle a millisecond boundary would reserve a moment one millisecond
        in the caller's future — a phantom pause of 1 ms the caller never asked
        for, paid by the first request to a host.
        """
        if now_ms is None:
            now_ms = self._now_ms()
        return await self._store.reserve_moment(
            key=self._key(host),
            now_ms=now_ms,
            interval_ms=self._interval_ms(),
            ttl_seconds=_seconds_until_midnight(self._clock),
        )

    async def wait(self, host: str) -> float:
        """Reserve a slot on `host`, sleeping until it is this caller's turn.

        Returns how long the caller slept. Hosts are keyed by their own name, so
        one host's pacing never delays another host's request.
        """
        now_ms = self._now_ms()
        delay_ms = await self.reserve(host, now_ms=now_ms) - now_ms
        if delay_ms <= 0:
            return 0.0
        self._paced += 1
        await self._sleep(delay_ms / 1000)
        return delay_ms / 1000

    def _interval_ms(self) -> int:
        return max(int(self.interval_seconds * 1000), 1)

    def _now_ms(self) -> int:
        return int(self._clock.now().timestamp() * 1000)

    def _key(self, host: str) -> str:
        return f"{KEY_PREFIX}rate:{host}"


__all__ = [
    "BROWSER_SLOTS_KEY",
    "BrowserSessionLimiter",
    "CounterStore",
    "DailyApplicationQuota",
    "HostRateLimiter",
    "InMemoryCounterStore",
    "LimitPolicy",
    "RedisCounterStore",
]
