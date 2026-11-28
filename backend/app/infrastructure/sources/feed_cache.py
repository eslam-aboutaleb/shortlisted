"""A short-lived cache for whole-feed job sources.

A feed such as Remote OK is served whole, yet one search pass asks it once
per query wording and then once more to refresh every posting it found. The
answer is the same each time, and every request costs the feed's bandwidth
and the pass's time, so the answer is reused for a short while.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

#: How long one fetched feed answer is reused.
FEED_CACHE_SECONDS = 120.0


class TtlCache:
    """Keyed answers that expire; concurrent askers share one load."""

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        ttl_seconds: float = FEED_CACHE_SECONDS,
    ) -> None:
        self._clock = clock
        self._ttl = ttl_seconds
        self._items: dict[Any, tuple[float, Any]] = {}
        self._lock = asyncio.Lock()

    async def get(self, key: Any, load: Callable[[], Awaitable[Any]]) -> Any:
        async with self._lock:
            held = self._items.get(key)
            if held is not None and self._clock() - held[0] < self._ttl:
                return held[1]
            value = await load()
            self._items[key] = (self._clock(), value)
            return value
