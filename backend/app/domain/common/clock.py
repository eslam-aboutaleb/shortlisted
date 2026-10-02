"""Clock and ID generation.

Nothing outside tests may call ``datetime.now()``, ``time.time()`` or ``uuid4``
directly. Time and identifiers arrive through these interfaces so that
behaviour is reproducible and every entity id is a durable workflow handle.
"""

from __future__ import annotations

import itertools
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Protocol, runtime_checkable

TimeProvider = Callable[[], datetime]


@runtime_checkable
class Clock(Protocol):
    """Source of the current instant, always timezone-aware in UTC."""

    def now(self) -> datetime:
        """Return the current UTC instant, with microsecond precision."""
        ...


@runtime_checkable
class IdGenerator(Protocol):
    """Source of opaque, collision-free identifiers."""

    def new_id(self) -> str:
        """Return a fresh identifier (UUIDv4 string by default)."""
        ...


@runtime_checkable
class RandomSource(Protocol):
    """Injectable randomness, so shuffles and jitter are reproducible."""

    def random(self) -> float:
        """Return a float in ``[0, 1)``."""
        ...

    def randint(self, low: int, high: int) -> int:
        """Return an int in the inclusive range ``[low, high]``."""
        ...


class SystemClock:
    """Wall-clock time. The only permitted production `Clock`."""

    def now(self) -> datetime:
        return datetime.now(UTC)


class FrozenClock:
    """A clock that does not advance unless a test moves it.

    Preferred over mocking ``datetime``: the test reads as a statement about
    time passing rather than about a patch.
    """

    def __init__(self, start: datetime | None = None) -> None:
        if start is None:
            start = datetime(2024, 1, 1, tzinfo=UTC)
        if start.tzinfo is None:
            raise ValueError("FrozenClock requires a timezone-aware datetime")
        self._now = start.astimezone(UTC)
        self._frozen = True

    def now(self) -> datetime:
        return self._now

    def advance(self, **delta: float) -> datetime:
        """Move the clock forward. Negative values are rejected."""
        if delta.get("seconds", 0) < 0 or delta.get("days", 0) < 0:
            raise ValueError("FrozenClock only moves forward")
        if delta.get("microseconds", 0) < 0:
            raise ValueError("FrozenClock only moves forward")
        self._now = self._now + timedelta(**delta)
        if self._frozen:
            self._frozen = False
        return self._now

    def freeze(self) -> None:
        self._frozen = True

    @property
    def frozen(self) -> bool:
        return self._frozen


class UuidGenerator:
    """UUIDv4 string identifiers."""

    def new_id(self) -> str:
        return str(uuid.uuid4())


class SequentialGenerator:
    """Deterministic identifiers for tests and fixtures: ``prefix-000001``."""

    def __init__(self, prefix: str = "id", *, width: int = 6) -> None:
        self._prefix = prefix
        self._width = width
        self._counter = itertools.count(1)

    def new_id(self) -> str:
        return f"{self._prefix}-{next(self._counter):0{self._width}d}"


class SystemRandomSource:
    """Non-deterministic randomness. The only permitted production source."""

    def __init__(self) -> None:
        import secrets

        self._secrets = secrets

    def random(self) -> float:
        return self._secrets.randbelow(10**9) / 10**9

    def randint(self, low: int, high: int) -> int:
        if high < low:
            raise ValueError(f"empty range: [{low}, {high}]")
        return low + self._secrets.randbelow(high - low + 1)


class SeededRandomSource:
    """Reproducible randomness for tests."""

    def __init__(self, seed: int = 0) -> None:
        import random

        # Not cryptographic, and never used as if it were: this is a
        # reproducibility helper for tests only.
        self._random = random.Random(seed)  # noqa: S311

    def random(self) -> float:
        return self._random.random()

    def randint(self, low: int, high: int) -> int:
        if high < low:
            raise ValueError(f"empty range: [{low}, {high}]")
        return self._random.randint(low, high)


def ensure_utc(value: datetime) -> datetime:
    """Coerce a datetime to UTC, assuming naive values are already UTC.

    Naive datetimes are rejected elsewhere in the codebase; this is the single
    conversion point at persistence and transport boundaries.
    """
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


__all__ = [
    "Clock",
    "FrozenClock",
    "IdGenerator",
    "RandomSource",
    "SeededRandomSource",
    "SequentialGenerator",
    "SystemClock",
    "SystemRandomSource",
    "TimeProvider",
    "UuidGenerator",
    "ensure_utc",
]
