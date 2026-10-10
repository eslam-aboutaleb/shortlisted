"""Salary value objects (spec §8).

The hard rule from the money module applies here too: a salary that
could not be resolved is ``SALARY_UNKNOWN``, never a guess. A figure
is only ever ``SALARY_KNOWN`` when it was parsed from the posting, and
only ``SALARY_STALE`` when a conversion was applied from an expired
rate. Bonus and equity are recorded next to the base, never inside it:
a hard salary filter must not be passable via a bonus.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import TYPE_CHECKING

from app.domain.common.errors import PermanentError
from app.domain.common.money import Money, SalaryPeriod
from app.domain.ports import FXRate

if TYPE_CHECKING:
    from app.domain.job.salary_parser import ParsedSalary

_CENTS = Decimal("0.01")


class SalaryState(StrEnum):
    """Lifecycle of a salary figure.

    The values mirror the ``jobs.salary_state`` database check
    constraint exactly: a value that cannot be persisted is a defect.
    """

    SALARY_UNKNOWN = "SALARY_UNKNOWN"
    SALARY_KNOWN = "SALARY_KNOWN"
    SALARY_STALE = "SALARY_STALE"


@dataclass(frozen=True, slots=True)
class PeriodAssumptions:
    """Documented assumptions behind period normalisation (spec §3.5.2).

    Defaults describe a full-time schedule: 52 weeks x 5 days x 8
    hours. Every multiplier is derived from these numbers so a
    customised assumption set stays internally consistent, and the
    consistency is checked at construction rather than trusted.
    """

    working_days_per_year: int = 260
    working_hours_per_year: int = 2080
    hours_per_day: int = 8
    weeks_per_year: int = 52
    months_per_year: int = 12

    def __post_init__(self) -> None:
        for name in (
            "working_days_per_year",
            "working_hours_per_year",
            "hours_per_day",
            "weeks_per_year",
            "months_per_year",
        ):
            if getattr(self, name) <= 0:
                raise PermanentError(
                    f"period assumption {name} must be positive",
                    details={name: getattr(self, name)},
                )
        if self.working_days_per_year * self.hours_per_day != self.working_hours_per_year:
            raise PermanentError(
                "period assumptions are inconsistent: "
                "working_days_per_year * hours_per_day must equal working_hours_per_year",
                details={
                    "working_days_per_year": self.working_days_per_year,
                    "hours_per_day": self.hours_per_day,
                    "working_hours_per_year": self.working_hours_per_year,
                },
            )

    def annual_multiplier(self, period: SalaryPeriod) -> Decimal:
        """Factor that projects one `period` unit onto a year.

        An unknown cadence has no defensible projection, so it raises
        rather than guessing (the same rule as `Money.annualize`).
        """
        multipliers: dict[SalaryPeriod, Decimal] = {
            SalaryPeriod.HOUR: Decimal(self.working_hours_per_year),
            SalaryPeriod.DAY: Decimal(self.working_days_per_year),
            SalaryPeriod.WEEK: Decimal(self.weeks_per_year),
            SalaryPeriod.MONTH: Decimal(self.months_per_year),
            SalaryPeriod.YEAR: Decimal("1"),
        }
        multiplier = multipliers.get(period)
        if multiplier is None:
            raise PermanentError(
                f"cannot annualize a {period.value} salary; the cadence is unknown"
            )
        return multiplier

    def monthly_divisor(self) -> Decimal:
        return Decimal(self.months_per_year)


#: The one place a default cadence assumption comes from.
DEFAULT_PERIOD_ASSUMPTIONS = PeriodAssumptions()


@dataclass(frozen=True, slots=True)
class MoneyRange:
    """A possibly-open-ended range in one currency and period."""

    min: Money | None = None
    max: Money | None = None

    def convert(self, rate: Decimal, target_currency: str) -> MoneyRange:
        return MoneyRange(
            min=self.min.convert(rate, target_currency) if self.min is not None else None,
            max=self.max.convert(rate, target_currency) if self.max is not None else None,
        )


@dataclass(frozen=True, slots=True)
class OriginalSalary:
    """The figures exactly as the posting stated them."""

    min: Money | None = None
    max: Money | None = None
    currency: str | None = None
    period: SalaryPeriod = SalaryPeriod.UNKNOWN
    raw_text: str | None = None


@dataclass(frozen=True, slots=True)
class NormalizedSalary:
    """The figures projected onto annual and monthly cadences."""

    annual: MoneyRange | None = None
    monthly: MoneyRange | None = None


@dataclass(frozen=True, slots=True)
class ConvertedSalary:
    """The figures converted to the two reporting currencies."""

    egp: NormalizedSalary | None = None
    usd: NormalizedSalary | None = None


@dataclass(frozen=True, slots=True)
class SalaryInfo:
    """The complete salary picture for one posting (spec §8).

    ``original`` keeps what was stated, ``normalized`` the annual and
    monthly projections, ``converted`` the EGP and USD views. Bonus
    and equity live beside the base, never inside it.
    """

    original: OriginalSalary = field(default_factory=OriginalSalary)
    normalized: NormalizedSalary = field(default_factory=NormalizedSalary)
    converted: ConvertedSalary = field(default_factory=ConvertedSalary)
    bonus: Money | None = None
    equity_raw: str | None = None
    state: SalaryState = SalaryState.SALARY_UNKNOWN
    #: The cadence assumptions the projection was built on (spec
    #: §3.5.2). They travel with the figure so that anything later
    #: comparing it - the salary policy's floor projection above all -
    #: is on the same axis: a posting annualized on one schedule cannot
    #: be tested against a floor annualized on another.
    assumptions: PeriodAssumptions = DEFAULT_PERIOD_ASSUMPTIONS

    @classmethod
    def from_parsed(
        cls,
        parsed: ParsedSalary,
        *,
        assumptions: PeriodAssumptions = DEFAULT_PERIOD_ASSUMPTIONS,
    ) -> SalaryInfo:
        """Build a known `SalaryInfo` from a parsed salary figure.

        `parsed` is a `salary_parser.ParsedSalary`. The parser
        module owns the free-text grammar; this module owns the
        value objects, and the import is type-only so the two
        stay decoupled at runtime.

        `assumptions` is recorded as `SalaryInfo.assumptions` so the
        cadence axis survives serialization and stays available to
        whatever compares this figure later.
        """
        original = OriginalSalary(
            min=parsed.min,
            max=parsed.max,
            currency=parsed.currency,
            period=parsed.period,
            raw_text=parsed.raw_text,
        )
        multiplier = assumptions.annual_multiplier(parsed.period)
        annual = _project(parsed.min, parsed.max, multiplier)
        monthly = _project_monthly(annual, assumptions)
        return cls(
            original=original,
            normalized=NormalizedSalary(annual=annual, monthly=monthly),
            bonus=parsed.bonus,
            equity_raw=parsed.equity_raw,
            state=SalaryState.SALARY_KNOWN,
            assumptions=assumptions,
        )

    def with_conversions(
        self,
        *,
        egp_rate: FXRate | None = None,
        usd_rate: FXRate | None = None,
        stale: bool = False,
    ) -> SalaryInfo:
        """Attach EGP and USD views computed from explicit rates.

        The rates must carry their own provenance; this method only
        does arithmetic. An unknown salary has nothing to convert and
        is returned unchanged, so a missing figure can never be
        fabricated here.
        """
        if not self.is_known:
            return self
        return SalaryInfo(
            original=self.original,
            normalized=self.normalized,
            converted=ConvertedSalary(
                egp=_convert_view(self.normalized, egp_rate, "EGP"),
                usd=_convert_view(self.normalized, usd_rate, "USD"),
            ),
            bonus=self.bonus,
            equity_raw=self.equity_raw,
            state=SalaryState.SALARY_STALE if stale else SalaryState.SALARY_KNOWN,
            assumptions=self.assumptions,
        )

    @property
    def is_known(self) -> bool:
        return self.state is not SalaryState.SALARY_UNKNOWN

    def to_dict(self) -> dict[str, object]:
        """JSON-safe lossless serialization (no Decimal, no datetime)."""
        return {
            "original": {
                "min": _money_dict(self.original.min),
                "max": _money_dict(self.original.max),
                "currency": self.original.currency,
                "period": self.original.period.value,
                "raw_text": self.original.raw_text,
            },
            "normalized": {
                "annual": _range_dict(self.normalized.annual),
                "monthly": _range_dict(self.normalized.monthly),
            },
            "converted": {
                "egp": _normalized_dict(self.converted.egp),
                "usd": _normalized_dict(self.converted.usd),
            },
            "bonus": _money_dict(self.bonus),
            "equity_raw": self.equity_raw,
            "state": self.state.value,
            "assumptions": _assumptions_dict(self.assumptions),
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> SalaryInfo:
        """Inverse of `to_dict`; raises `PermanentError` on a bad shape."""
        try:
            original_map = _expect_mapping(data["original"], "original")
            normalized_map = _expect_mapping(data["normalized"], "normalized")
            converted_map = _expect_mapping(data["converted"], "converted")
            return cls(
                original=OriginalSalary(
                    min=_money_from_dict(original_map.get("min")),
                    max=_money_from_dict(original_map.get("max")),
                    currency=_optional_str(original_map.get("currency")),
                    period=SalaryPeriod(str(original_map.get("period", "UNKNOWN"))),
                    raw_text=_optional_str(original_map.get("raw_text")),
                ),
                normalized=NormalizedSalary(
                    annual=_range_from_dict(normalized_map.get("annual")),
                    monthly=_range_from_dict(normalized_map.get("monthly")),
                ),
                converted=ConvertedSalary(
                    egp=_normalized_from_dict(converted_map.get("egp")),
                    usd=_normalized_from_dict(converted_map.get("usd")),
                ),
                bonus=_money_from_dict(data.get("bonus")),
                equity_raw=_optional_str(data.get("equity_raw")),
                state=SalaryState(str(data.get("state", SalaryState.SALARY_UNKNOWN.value))),
                # A payload written before assumptions were recorded
                # still carries a figure projected on the defaults, so
                # the defaults are what that figure was built on.
                assumptions=_assumptions_from_dict(data.get("assumptions")),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise PermanentError(f"invalid SalaryInfo payload: {exc}") from exc


def _project(min: Money | None, max: Money | None, multiplier: Decimal) -> MoneyRange | None:
    if min is None and max is None:
        return None
    return MoneyRange(min=_scaled(min, multiplier), max=_scaled(max, multiplier))


def _project_monthly(
    annual: MoneyRange | None, assumptions: PeriodAssumptions
) -> MoneyRange | None:
    if annual is None:
        return None
    divisor = assumptions.monthly_divisor()
    return MoneyRange(
        min=_divided(annual.min, divisor),
        max=_divided(annual.max, divisor),
    )


def _divided(money: Money | None, divisor: Decimal) -> Money | None:
    if money is None:
        return None
    return Money.of(
        (money.amount / divisor).quantize(_CENTS, rounding=ROUND_HALF_UP),
        money.currency,
    )


def _scaled(money: Money | None, factor: Decimal) -> Money | None:
    if money is None:
        return None
    return Money.of(
        (money.amount * factor).quantize(_CENTS, rounding=ROUND_HALF_UP),
        money.currency,
    )


def _convert_view(
    normalized: NormalizedSalary, rate: FXRate | None, currency: str
) -> NormalizedSalary | None:
    if rate is None:
        return None
    return NormalizedSalary(
        annual=normalized.annual.convert(rate.rate, currency)
        if normalized.annual is not None
        else None,
        monthly=normalized.monthly.convert(rate.rate, currency)
        if normalized.monthly is not None
        else None,
    )


def _money_dict(money: Money | None) -> dict[str, str] | None:
    if money is None:
        return None
    return {"amount": str(money.amount), "currency": money.currency}


def _money_from_dict(data: object) -> Money | None:
    if data is None:
        return None
    mapping = _expect_mapping(data, "money")
    return Money.of(str(mapping["amount"]), str(mapping["currency"]))


def _range_dict(rng: MoneyRange | None) -> dict[str, object] | None:
    if rng is None:
        return None
    return {"min": _money_dict(rng.min), "max": _money_dict(rng.max)}


def _range_from_dict(data: object) -> MoneyRange | None:
    if data is None:
        return None
    mapping = _expect_mapping(data, "money range")
    return MoneyRange(
        min=_money_from_dict(mapping.get("min")),
        max=_money_from_dict(mapping.get("max")),
    )


def _normalized_dict(normalized: NormalizedSalary | None) -> dict[str, object] | None:
    if normalized is None:
        return None
    return {
        "annual": _range_dict(normalized.annual),
        "monthly": _range_dict(normalized.monthly),
    }


def _normalized_from_dict(data: object) -> NormalizedSalary | None:
    if data is None:
        return None
    mapping = _expect_mapping(data, "normalized salary")
    return NormalizedSalary(
        annual=_range_from_dict(mapping.get("annual")),
        monthly=_range_from_dict(mapping.get("monthly")),
    )


def _expect_mapping(data: object, label: str) -> dict[str, object]:
    if not isinstance(data, dict):
        raise TypeError(f"{label} must be a mapping")
    return data


def _assumptions_dict(assumptions: PeriodAssumptions) -> dict[str, object]:
    """JSON-safe form: five integers, no Decimal."""
    return {
        "working_days_per_year": assumptions.working_days_per_year,
        "working_hours_per_year": assumptions.working_hours_per_year,
        "hours_per_day": assumptions.hours_per_day,
        "weeks_per_year": assumptions.weeks_per_year,
        "months_per_year": assumptions.months_per_year,
    }


def _assumptions_from_dict(data: object) -> PeriodAssumptions:
    """Rebuild the cadence schedule a figure was projected on.

    A payload written before assumptions were recorded still carries a
    figure projected on the documented defaults, so a missing or
    unusable value means exactly those defaults rather than no axis. An
    inconsistent set is refused rather than silently repaired, because a
    projection built on a repaired assumption is not the projection the
    posting was published with.
    """
    if not isinstance(data, dict):
        return DEFAULT_PERIOD_ASSUMPTIONS
    try:
        return PeriodAssumptions(
            working_days_per_year=int(data.get("working_days_per_year", 260)),
            working_hours_per_year=int(data.get("working_hours_per_year", 2080)),
            hours_per_day=int(data.get("hours_per_day", 8)),
            weeks_per_year=int(data.get("weeks_per_year", 52)),
            months_per_year=int(data.get("months_per_year", 12)),
        )
    except (TypeError, ValueError):
        return DEFAULT_PERIOD_ASSUMPTIONS


def _optional_str(data: object) -> str | None:
    if data is None:
        return None
    if not isinstance(data, str):
        raise TypeError(f"expected a string, got {type(data).__name__}")
    return data


__all__ = [
    "DEFAULT_PERIOD_ASSUMPTIONS",
    "ConvertedSalary",
    "MoneyRange",
    "NormalizedSalary",
    "OriginalSalary",
    "PeriodAssumptions",
    "SalaryInfo",
    "SalaryState",
]
