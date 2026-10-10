"""Money and currency value objects.

Salary handling has a hard rule: **no invented conversions**. A rate always
carries the instant it was observed and the source that published it, so a
filter can decide whether a figure is trustworthy instead of guessing. A job
whose salary cannot be resolved stays ``SALARY_UNKNOWN`` and is surfaced, never
silently dropped or fabricated.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from enum import StrEnum
from typing import TYPE_CHECKING

from app.domain.common.errors import PermanentError

if TYPE_CHECKING:
    from app.domain.job.salary import PeriodAssumptions

_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_RATE_PAIR_RE = re.compile(r"^([A-Z]{3})/([A-Z]{3})$")


class SalaryPeriod(StrEnum):
    """Normalised pay cadence. Adapters must map onto exactly one of these."""

    HOUR = "HOUR"
    DAY = "DAY"
    WEEK = "WEEK"
    MONTH = "MONTH"
    YEAR = "YEAR"
    UNKNOWN = "UNKNOWN"


class SalaryKind(StrEnum):
    BASE = "BASE"
    TOTAL = "TOTAL"
    ESTIMATE = "ESTIMATE"
    UNKNOWN = "UNKNOWN"


def validate_currency(code: str) -> str:
    """Return a validated upper-case ISO-4217 code, or raise."""
    candidate = code.strip().upper()
    if not _CURRENCY_RE.match(candidate):
        raise PermanentError(
            f"invalid currency code {code!r}: expected 3 letters (ISO 4217)",
            details={"currency": code},
        )
    return candidate


@dataclass(frozen=True, slots=True)
class Money:
    """An amount in a single currency.

    Decimal-based and immutable. `Decimal` is required, not optional: binary
    floats cannot represent currency without drift, and drift in a salary floor
    filter is a correctness bug.
    """

    amount: Decimal
    currency: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "currency", validate_currency(self.currency))
        if not isinstance(self.amount, Decimal):
            # Unreachable for a typed caller, reachable from JSON and from
            # `Money(**payload)`. Cheap to keep, expensive to lose.
            object.__setattr__(  # type: ignore[unreachable]
                self, "amount", Decimal(str(self.amount))
            )
        if self.amount.is_nan() or self.amount.is_infinite():
            raise PermanentError(f"money amount must be finite, got {self.amount}")

    @classmethod
    def of(cls, amount: Decimal | str | int, currency: str) -> Money:
        try:
            value = amount if isinstance(amount, Decimal) else Decimal(str(amount))
        except InvalidOperation as exc:
            raise PermanentError(f"invalid money amount: {amount!r}") from exc
        return cls(amount=value, currency=currency)

    @property
    def is_known(self) -> bool:
        return True

    def convert(self, rate: Decimal, target_currency: str) -> Money:
        """Convert using an explicit rate. Never fetches a rate itself.

        The caller must supply a rate carrying its own timestamp and source;
        this method records only the arithmetic, keeping the provenance
        decision at the call site where the rate metadata lives.
        """
        if not isinstance(rate, Decimal):
            # Defensive: a rate parsed from JSON arrives as a float or str.
            rate = Decimal(str(rate))  # type: ignore[unreachable]
        if rate <= 0:
            raise PermanentError(f"conversion rate must be positive, got {rate}")
        return Money(
            amount=(self.amount * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
            currency=validate_currency(target_currency),
        )

    def annualize(
        self, period: SalaryPeriod, *, assumptions: PeriodAssumptions | None = None
    ) -> Money:
        """Project a periodic amount onto a year (spec §3.5.2).

        The multiplier is a **count of periods per year** - twelve
        months, fifty-two weeks, 260 working days, 2,080 hours - read
        from `PeriodAssumptions`, the one place cadence arithmetic
        lives. It is deliberately not an hours ratio: "hours per
        period" made a 1,000/month posting project to 173,333.33 a
        year, because a month was 173.33 hours and each hour was
        already an annual figure.

        `assumptions` defaults to the documented full-time schedule;
        passing a deployment's own schedule keeps this projection on
        the same axis as the salary projection built by
        `SalaryInfo.from_parsed`.

        `UNKNOWN` has no defensible projection, so it raises rather
        than guessing: an unknown cadence must surface as unknown.
        """
        from app.domain.job.salary import DEFAULT_PERIOD_ASSUMPTIONS

        schedule = assumptions if assumptions is not None else DEFAULT_PERIOD_ASSUMPTIONS
        multiplier = schedule.annual_multiplier(period)
        if period is SalaryPeriod.YEAR:
            return self
        return Money(
            amount=(self.amount * multiplier).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
            currency=self.currency,
        )

    def __str__(self) -> str:
        return f"{self.amount} {self.currency}"


@dataclass(frozen=True, slots=True)
class UnknownMoney:
    """Explicit "we do not know", as a first-class value.

    A union of `Money | UnknownMoney` makes the unknown case impossible to
    overlook: callers must handle it, and a missing figure can never be
    silently rendered as zero.
    """

    reason: str = "not_disclosed"

    @property
    def is_known(self) -> bool:
        return False

    def __str__(self) -> str:
        return f"UNKNOWN ({self.reason})"


MoneyLike = Money | UnknownMoney


def normalize_rate_pair(base: str, quote: str) -> str:
    """Return the canonical ``BASE/QUOTE`` key used to look up a cached rate."""
    b, q = validate_currency(base), validate_currency(quote)
    if b == q:
        raise PermanentError("cannot build a rate pair for identical currencies")
    return f"{b}/{q}"


def parse_rate_pair(pair: str) -> tuple[str, str]:
    """Inverse of :func:`normalize_rate_pair`."""
    match = _RATE_PAIR_RE.match(pair.strip().upper())
    if not match:
        raise PermanentError(f"invalid rate pair {pair!r}: expected 'BASE/QUOTE'")
    return match.group(1), match.group(2)


__all__ = [
    "Money",
    "MoneyLike",
    "SalaryKind",
    "SalaryPeriod",
    "UnknownMoney",
    "normalize_rate_pair",
    "parse_rate_pair",
    "validate_currency",
]
