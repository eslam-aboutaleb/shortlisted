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

from app.domain.common.errors import PermanentError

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

    @property
    def hours_per_year(self) -> Decimal | None:
        """Approximate annual hours, used to compare cadences.

        2080 h/year (40h x 52w). Day = 8h, week = 40h, month = 173.33h.
        Deliberately approximate: it exists only to order offers, and a
        converted figure is always labelled as a conversion.
        """
        return {
            SalaryPeriod.HOUR: Decimal("2080"),
            SalaryPeriod.DAY: Decimal("2080") / Decimal("260"),
            SalaryPeriod.WEEK: Decimal("2080") / Decimal("52"),
            SalaryPeriod.MONTH: Decimal("2080") / Decimal("12"),
            SalaryPeriod.YEAR: Decimal("1"),
        }.get(self)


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

    def annualize(self, period: SalaryPeriod) -> Money:
        """Project a periodic amount onto a year.

        `UNKNOWN` has no defensible projection, so it raises rather than
        guessing: an unknown cadence must surface as unknown.
        """
        hours = period.hours_per_year
        if hours is None:
            raise PermanentError(
                f"cannot annualize a {period.value} salary; the cadence is unknown"
            )
        if period is SalaryPeriod.YEAR:
            return self
        return Money(
            amount=(self.amount * hours).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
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
