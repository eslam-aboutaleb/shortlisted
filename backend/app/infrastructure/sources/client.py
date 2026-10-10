"""The shared HTTP client for source adapters.

One client, one timeout policy: a source never constructs
its own transport, so timeouts and redirect policy cannot
drift between adapters.

Two more things every adapter needs the same way live here,
because copying them into each adapter is exactly how they
drift. `RateLimiter` paces one host, and `backoff_seconds`
turns a throttled response into a jittered delay, so two
throttled adapters cannot wake in lockstep.

Credential handling is a client policy: `follow_redirects`
is opt-in, because a redirect can carry a header credential
to a host the caller never named.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import httpx

DEFAULT_TIMEOUT_SECONDS = 30.0

#: How long a source may wait between two attempts, however far the
#: exponential grows: one absurd `Retry-After` must not pin a worker.
MAX_BACKOFF_SECONDS = 30.0

Sleeper = Callable[[float], Awaitable[None]]
Jitter = Callable[[], float]


async def sleep(seconds: float) -> None:
    """The default sleeper, for wiring that runs in a real event loop."""
    await asyncio.sleep(seconds)


class RateLimiter:
    """Per-host request pacing from `rate_limit_per_host_rps`.

    The clock and the sleeper are injected, so a test
    observes the pacing without waiting real time. An `rps`
    of zero or less means no pacing at all, which is what a
    test that does not care about pacing asks for.
    """

    def __init__(
        self,
        rps: float,
        *,
        clock: Callable[[], float],
        sleeper: Sleeper,
    ) -> None:
        self._min_interval = 1.0 / rps if rps > 0 else 0.0
        self._clock = clock
        self._sleeper = sleeper
        self._last: dict[str, float] = {}

    async def acquire(self, host: str) -> None:
        """Wait until this host may be requested again."""
        if self._min_interval <= 0:
            return
        now = self._clock()
        last = self._last.get(host)
        if last is not None:
            delay = self._min_interval - (now - last)
            if delay > 0:
                await self._sleeper(delay)
        self._last[host] = self._clock()


def retry_after(response: httpx.Response) -> float | None:
    """The `Retry-After` delay in seconds, or `None` when it cannot be read.

    Only the delta-seconds form is understood. An HTTP-date header, and a
    negative one, fall back to the caller's own backoff rather than being
    guessed at.
    """
    header = response.headers.get("Retry-After")
    if header is None:
        return None
    try:
        delay = float(header.strip())
    except ValueError:
        return None
    return delay if delay >= 0 else None


def backoff_seconds(base: float, attempt: int, *, cap: float, rng: Jitter) -> float:
    """A capped exponential backoff, spread by jitter.

    `rng` is the injected randomness and must return a float in `[0, 1)`.
    The delay lands in `[0.5, 1.5)` times the capped backoff, so the same
    throttled provider never wakes every caller in the same instant.
    """
    scaled = min(base * (2.0**attempt), cap)
    return scaled * (0.5 + rng())


def backoff_for_response(
    response: httpx.Response,
    base: float,
    attempt: int,
    *,
    cap: float,
    rng: Jitter,
) -> float:
    """The delay before the next attempt at a throttled request.

    A server-stated `Retry-After` wins over the exponential, capped so one
    absurd header cannot hold a worker down; without one the delay is this
    caller's own capped exponential with jitter.
    """
    stated = retry_after(response)
    if stated is not None:
        return min(stated, cap)
    return backoff_seconds(base, attempt, cap=cap, rng=rng)


def build_source_client(
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    follow_redirects: bool = True,
) -> httpx.AsyncClient:
    """A client for source adapters, with a bounded timeout.

    Redirects are opt-in because following one can carry a request header
    credential to a host the caller never named. An adapter that sends a
    key in a header asks for `follow_redirects=False` and treats the
    redirect as an error.
    """
    return httpx.AsyncClient(timeout=timeout, follow_redirects=follow_redirects)


__all__ = [
    "DEFAULT_TIMEOUT_SECONDS",
    "MAX_BACKOFF_SECONDS",
    "RateLimiter",
    "Sleeper",
    "backoff_for_response",
    "backoff_seconds",
    "build_source_client",
    "retry_after",
    "sleep",
]
