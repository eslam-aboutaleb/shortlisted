"""Cadence projection in `Money.annualize` (spec §3.5.2).

The multiplier is a *count of periods per year*, never an hours ratio:
a month is twelve months, a week is fifty-two weeks, a working day is
one of 260. `SalaryPeriod.hours_per_year` used to turn a monthly figure
into 173.33 "hours", so `annualize(MONTH)` multiplied by that ratio and
inflated a 1,000/month posting into 173,333.33 a year. It is latent
today only because every caller passes `YEAR`; the unit test below is
what stops the next non-`YEAR` caller from silently corrupting
compensation.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.domain.common.errors import PermanentError
from app.domain.common.money import Money, SalaryPeriod
from app.domain.job.salary import (
    DEFAULT_PERIOD_ASSUMPTIONS,
    PeriodAssumptions,
    SalaryInfo,
)
from app.domain.job.salary_parser import ParsedSalary

pytestmark = pytest.mark.unit

#: The documented full-time year (spec §3.5.2): 52 weeks x 5 days x 8
#: hours. Written out here so the test states the expectation rather
#: than importing the module under test to learn what it expects.
EXPECTED_MULTIPLIERS: dict[SalaryPeriod, Decimal] = {
    SalaryPeriod.HOUR: Decimal("2080"),
    SalaryPeriod.DAY: Decimal("260"),
    SalaryPeriod.WEEK: Decimal("52"),
    SalaryPeriod.MONTH: Decimal("12"),
    SalaryPeriod.YEAR: Decimal("1"),
}


def test_annualize_multiplies_by_the_number_of_periods_in_a_year() -> None:
    assert Money.of("1000", "USD").annualize(SalaryPeriod.MONTH).amount == Decimal(
        "12000.00"
    )
    assert Money.of("1000", "USD").annualize(SalaryPeriod.WEEK).amount == Decimal(
        "52000.00"
    )
    assert Money.of("1000", "USD").annualize(SalaryPeriod.DAY).amount == Decimal(
        "260000.00"
    )
    assert Money.of("50", "USD").annualize(SalaryPeriod.HOUR).amount == Decimal(
        "104000.00"
    )


def test_annualize_yearly_is_the_identity() -> None:
    money = Money.of("1000", "USD")
    assert money.annualize(SalaryPeriod.YEAR) is money


def test_annualize_agrees_with_period_assumptions_for_every_cadence() -> None:
    """The two projections must never disagree (spec §3.5.2).

    `Money.annualize` and `PeriodAssumptions.annual_multiplier` are the
    same cadence arithmetic in two places. A future change to one that
    does not reach the other is a defect, so it is pinned here.
    """
    assumptions = DEFAULT_PERIOD_ASSUMPTIONS
    for period, multiplier in EXPECTED_MULTIPLIERS.items():
        assert assumptions.annual_multiplier(period) == multiplier, period
        money = Money.of("1234.56", "USD")
        assert money.annualize(period).amount == money.amount * multiplier, period


def test_annualize_agrees_with_the_salary_projection() -> None:
    """`Money.annualize` and `SalaryInfo.from_parsed` project identically.

    The floor policy compares a projected posting against a projected
    floor. If the two projections used different multipliers, a
    1,000/month posting would be tested against a floor annualized on a
    different axis.
    """
    parsed = ParsedSalary(
        min=Money.of("1000", "USD"),
        max=None,
        currency="USD",
        period=SalaryPeriod.MONTH,
        raw_text="1000 USD per month",
    )
    info = SalaryInfo.from_parsed(parsed)
    assert info.normalized.annual is not None
    assert info.normalized.annual.min == Money.of("1000", "USD").annualize(
        SalaryPeriod.MONTH
    )


def test_annualize_honours_injected_assumptions() -> None:
    """A deployment's own schedule is the axis, not the default one."""
    assumptions = PeriodAssumptions(
        working_days_per_year=240, working_hours_per_year=1920
    )
    assert Money.of("1000", "USD").annualize(SalaryPeriod.MONTH).amount == Decimal(
        "12000.00"
    )
    assert Money.of("8", "USD").annualize(
        SalaryPeriod.HOUR, assumptions=assumptions
    ).amount == (Decimal("15360.00"))
    assert Money.of("1000", "USD").annualize(
        SalaryPeriod.DAY, assumptions=assumptions
    ).amount == Decimal("240000.00")


def test_annualize_unknown_period_raises_rather_than_guessing() -> None:
    """An unknown cadence has no defensible projection (spec §8)."""
    with pytest.raises(PermanentError):
        Money.of("1000", "USD").annualize(SalaryPeriod.UNKNOWN)


def test_annualize_keeps_the_currency_and_rounds_half_up() -> None:
    assert Money.of("1", "EGP").annualize(SalaryPeriod.MONTH).currency == "EGP"
    assert Money.of("0.005", "EGP").annualize(SalaryPeriod.MONTH).amount == Decimal(
        "0.06"
    )
