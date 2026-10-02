"""Scripted `FXRateProvider` for tests.

The real providers (Frankfurter, ExchangeRateHost, OpenExchangeRates, manual)
are exercised in the `integration` suite. This fake exists so filter and salary
tests can pin an exact rate, and so the `SALARY_UNKNOWN` path can be tested
without waiting on a live lookup.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from app.domain.common.money import normalize_rate_pair
from app.domain.ports import FXRate


class FakeFXRateProvider:
    """Returns pre-seeded rates; None for anything not seeded."""

    def __init__(
        self,
        rates: dict[str, Decimal] | None = None,
        *,
        name: str = "fake",
        rate_timestamp: datetime | None = None,
        requires_credentials: bool = False,
    ) -> None:
        self.name = name
        self._requires_credentials = requires_credentials
        self._configured = True
        # Keys are normalized 'BASE/QUOTE'; values are rates.
        self._rates = {
            normalize_rate_pair(*pair.split("/")): Decimal(str(rate))
            for pair, rate in (rates or {}).items()
        }
        self._timestamp = rate_timestamp
        self.calls: list[str] = []

    @property
    def requires_credentials(self) -> bool:
        return self._requires_credentials

    def set_rate(self, base: str, quote: str, rate: Decimal | float) -> None:
        self._rates[normalize_rate_pair(base, quote)] = Decimal(str(rate))

    def remove_rate(self, base: str, quote: str) -> None:
        self._rates.pop(normalize_rate_pair(base, quote), None)

    def set_configured(self, configured: bool) -> None:
        self._configured = configured

    def set_timestamp(self, timestamp: datetime) -> None:
        self._timestamp = timestamp

    async def is_configured(self) -> bool:
        return self._configured

    async def supports(self, base: str, quote: str) -> bool:
        try:
            return normalize_rate_pair(base, quote) in self._rates
        except Exception:
            return False

    async def get_rate(self, base: str, quote: str) -> FXRate | None:
        pair = normalize_rate_pair(base, quote)
        self.calls.append(pair)
        rate = self._rates.get(pair)
        if rate is None:
            # None is the honest answer for an unsupported pair. It must become
            # SALARY_UNKNOWN upstream, never a fabricated conversion.
            return None
        # A missing timestamp must still be timezone-aware: a naive datetime
        # compared against an aware one raises, and a fake provider is exactly
        # where that bug would hide.
        timestamp = self._timestamp or datetime.fromtimestamp(0, tz=UTC)
        return FXRate(
            base=pair.split("/")[0],
            quote=pair.split("/")[1],
            rate=rate,
            rate_timestamp=timestamp,
            source=self.name,
            fetched_at=timestamp,
        )


__all__ = ["FakeFXRateProvider"]
