"""Salary policy evaluation (spec §8): the never-a-guess rule.

The policy is a pure domain function of the posting's salary, the
candidate's floors and the FX provider's rates. Every outcome is
one of five explicit verdicts; a stale or missing rate is surfaced,
never silently guessed.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.domain.common.clock import FrozenClock
from app.domain.common.money import Money, SalaryPeriod
from app.domain.job.salary import (
    DEFAULT_PERIOD_ASSUMPTIONS,
    PeriodAssumptions,
    SalaryInfo,
    SalaryState,
)
from app.domain.job.salary_parser import ParsedSalary
from app.domain.job.salary_policy import (
    DEFAULT_MAX_RATE_AGE_DAYS,
    SalaryOutcome,
    SalaryVerdict,
    evaluate,
)
from app.domain.ports import FXRate

pytestmark = pytest.mark.unit

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)


class FakeFXProvider:
    """A deterministic FX provider: fixed rates, fixed staleness."""

    name = "fake-fx"

    def __init__(
        self,
        *,
        rates: dict[tuple[str, str], Decimal] | None = None,
        rate_timestamp: datetime | None = None,
    ) -> None:
        self._rates = rates or {}
        self._rate_timestamp = rate_timestamp or NOW
        self.calls: list[tuple[str, str]] = []

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return True

    async def get_rate(self, base: str, quote: str) -> FXRate | None:
        self.calls.append((base, quote))
        rate = self._rates.get((base, quote))
        if rate is None:
            return None
        return FXRate(
            base=base,
            quote=quote,
            rate=rate,
            rate_timestamp=self._rate_timestamp,
            source=self.name,
            fetched_at=NOW,
        )

    async def supports(self, base: str, quote: str) -> bool:
        return (base, quote) in self._rates


def _salary(
    *,
    min: str | None = None,
    max: str | None = None,
    currency: str = "USD",
    period: SalaryPeriod = SalaryPeriod.YEAR,
    assumptions: PeriodAssumptions = DEFAULT_PERIOD_ASSUMPTIONS,
) -> SalaryInfo:
    return SalaryInfo.from_parsed(
        ParsedSalary(
            min=Money.of(min, currency) if min is not None else None,
            max=Money.of(max, currency) if max is not None else None,
            currency=currency,
            period=period,
            raw_text=f"{min or max} {currency} per {period.value}",
        ),
        assumptions=assumptions,
    )


async def _evaluate(
    salary: SalaryInfo | None,
    *,
    floors: dict[tuple[str, str], int],
    require_disclosed_salary: bool = False,
    fx: FakeFXProvider,
) -> SalaryVerdict:
    return await evaluate(
        salary,
        floors,
        require_disclosed_salary,
        fx,
        clock=FrozenClock(start=NOW),
    )


async def test_below_the_minimum_is_rejected() -> None:
    salary = _salary(min="80000", max="90000")
    verdict = await _evaluate(
        salary,
        floors={("USD", "YEAR"): 100000},
        fx=FakeFXProvider(),
    )
    assert verdict.outcome is SalaryOutcome.REJECT
    assert not verdict.passes
    assert "below_minimum" in verdict.reasons


async def test_exactly_equal_to_the_floor_is_eligible() -> None:
    salary = _salary(min="100000", max="100000")
    verdict = await _evaluate(
        salary,
        floors={("USD", "YEAR"): 100000},
        fx=FakeFXProvider(),
    )
    assert verdict.outcome is SalaryOutcome.ELIGIBLE
    assert verdict.passes
    assert verdict.reasons == ()


async def test_a_range_overlapping_the_floor_is_review() -> None:
    salary = _salary(min="80000", max="120000")
    verdict = await _evaluate(
        salary,
        floors={("USD", "YEAR"): 100000},
        fx=FakeFXProvider(),
    )
    assert verdict.outcome is SalaryOutcome.REVIEW
    assert verdict.passes
    assert "range_overlaps_floor" in verdict.reasons


async def test_a_whole_range_above_the_floor_is_eligible() -> None:
    salary = _salary(min="120000", max="150000")
    verdict = await _evaluate(
        salary,
        floors={("USD", "YEAR"): 100000},
        fx=FakeFXProvider(),
    )
    assert verdict.outcome is SalaryOutcome.ELIGIBLE


async def test_an_unknown_salary_is_salary_unknown_and_passes() -> None:
    verdict = await _evaluate(
        SalaryInfo(),
        floors={("USD", "YEAR"): 100000},
        fx=FakeFXProvider(),
    )
    assert verdict.outcome is SalaryOutcome.SALARY_UNKNOWN
    assert verdict.passes
    assert "salary_not_disclosed" in verdict.reasons


async def test_an_unknown_salary_is_rejected_when_disclosure_is_required() -> None:
    verdict = await _evaluate(
        SalaryInfo(),
        floors={("USD", "YEAR"): 100000},
        require_disclosed_salary=True,
        fx=FakeFXProvider(),
    )
    assert verdict.outcome is SalaryOutcome.REJECT
    assert not verdict.passes


async def test_no_salary_at_all_is_salary_unknown() -> None:
    verdict = await _evaluate(
        None,
        floors={("USD", "YEAR"): 100000},
        fx=FakeFXProvider(),
    )
    assert verdict.outcome is SalaryOutcome.SALARY_UNKNOWN


async def test_hourly_salaries_are_annualized_before_comparison() -> None:
    salary = _salary(min="50", max="60", period=SalaryPeriod.HOUR)
    verdict = await _evaluate(
        salary,
        floors={("USD", "YEAR"): 100000},
        fx=FakeFXProvider(),
    )
    assert verdict.outcome is SalaryOutcome.ELIGIBLE
    assert salary.normalized.annual is not None
    assert salary.normalized.annual.min == Money.of("104000.00", "USD")


async def test_daily_salaries_are_annualized_before_comparison() -> None:
    salary = _salary(min="400", period=SalaryPeriod.DAY)
    verdict = await _evaluate(
        salary,
        floors={("USD", "YEAR"): 100000},
        fx=FakeFXProvider(),
    )
    assert verdict.outcome is SalaryOutcome.ELIGIBLE
    assert salary.normalized.annual is not None
    assert salary.normalized.annual.min == Money.of("104000.00", "USD")


async def test_monthly_salaries_are_annualized_before_comparison() -> None:
    salary = _salary(min="25000", period=SalaryPeriod.MONTH)
    verdict = await _evaluate(
        salary,
        floors={("USD", "YEAR"): 100000},
        fx=FakeFXProvider(),
    )
    assert verdict.outcome is SalaryOutcome.ELIGIBLE
    assert salary.normalized.annual is not None
    assert salary.normalized.annual.min == Money.of("300000.00", "USD")


async def test_a_floor_in_another_period_is_annualized() -> None:
    salary = _salary(min="300000", period=SalaryPeriod.YEAR)
    verdict = await _evaluate(
        salary,
        floors={("USD", "MONTH"): 25000},
        fx=FakeFXProvider(),
    )
    assert verdict.outcome is SalaryOutcome.ELIGIBLE


async def test_egp_and_usd_floors_are_both_checked() -> None:
    salary = _salary(min="100000", currency="USD")
    fx = FakeFXProvider(rates={("USD", "EGP"): Decimal("48")})
    verdict = await _evaluate(
        salary,
        floors={("USD", "YEAR"): 100000, ("EGP", "YEAR"): 4_800_000},
        fx=fx,
    )
    assert verdict.outcome is SalaryOutcome.ELIGIBLE


async def test_a_failing_egp_floor_rejects_even_when_usd_passes() -> None:
    salary = _salary(min="100000", max="100000", currency="USD")
    fx = FakeFXProvider(rates={("USD", "EGP"): Decimal("48")})
    verdict = await _evaluate(
        salary,
        floors={("USD", "YEAR"): 100000, ("EGP", "YEAR"): 10_000_000},
        fx=fx,
    )
    assert verdict.outcome is SalaryOutcome.REJECT
    assert "below_minimum" in verdict.reasons


async def test_the_same_currency_needs_no_fx_rate() -> None:
    salary = _salary(min="100000", currency="EGP")
    verdict = await _evaluate(
        salary,
        floors={("EGP", "YEAR"): 100000},
        fx=FakeFXProvider(),
    )
    assert verdict.outcome is SalaryOutcome.ELIGIBLE


async def test_a_missing_fx_rate_is_salary_unknown_never_a_guess() -> None:
    salary = _salary(min="100000", currency="USD")
    verdict = await _evaluate(
        salary,
        floors={("EGP", "YEAR"): 100000},
        fx=FakeFXProvider(),
    )
    assert verdict.outcome is SalaryOutcome.SALARY_UNKNOWN
    assert "fx_rate_unavailable" in verdict.reasons


async def test_a_stale_fx_rate_is_flagged_stale() -> None:
    salary = _salary(min="100000", currency="USD")
    stale = NOW - timedelta(days=DEFAULT_MAX_RATE_AGE_DAYS + 1)
    fx = FakeFXProvider(
        rates={("USD", "EGP"): Decimal("48")},
        rate_timestamp=stale,
    )
    verdict = await _evaluate(
        salary,
        floors={("EGP", "YEAR"): 100000},
        fx=fx,
    )
    assert verdict.outcome is SalaryOutcome.STALE
    assert verdict.passes
    assert "fx_rate_stale" in verdict.reasons


async def test_a_fresh_fx_rate_is_not_stale() -> None:
    salary = _salary(min="100000", currency="USD")
    fresh = NOW - timedelta(days=DEFAULT_MAX_RATE_AGE_DAYS - 1)
    fx = FakeFXProvider(
        rates={("USD", "EGP"): Decimal("48")},
        rate_timestamp=fresh,
    )
    verdict = await _evaluate(
        salary,
        floors={("EGP", "YEAR"): 100000},
        fx=fx,
    )
    assert verdict.outcome is SalaryOutcome.ELIGIBLE


async def test_a_min_only_salary_below_the_floor_is_review() -> None:
    salary = _salary(min="80000")
    verdict = await _evaluate(
        salary,
        floors={("USD", "YEAR"): 100000},
        fx=FakeFXProvider(),
    )
    assert verdict.outcome is SalaryOutcome.REVIEW


async def test_a_max_only_salary_below_the_floor_is_rejected() -> None:
    salary = _salary(max="80000")
    verdict = await _evaluate(
        salary,
        floors={("USD", "YEAR"): 100000},
        fx=FakeFXProvider(),
    )
    assert verdict.outcome is SalaryOutcome.REJECT


async def test_a_max_only_salary_above_the_floor_is_review() -> None:
    salary = _salary(max="120000")
    verdict = await _evaluate(
        salary,
        floors={("USD", "YEAR"): 100000},
        fx=FakeFXProvider(),
    )
    assert verdict.outcome is SalaryOutcome.REVIEW


async def test_no_floors_means_any_known_salary_is_eligible() -> None:
    verdict = await _evaluate(_salary(min="1"), floors={}, fx=FakeFXProvider())
    assert verdict.outcome is SalaryOutcome.ELIGIBLE


async def test_the_worst_floor_outcome_wins() -> None:
    salary = _salary(min="100000", max="100000", currency="USD")
    fx = FakeFXProvider(rates={("USD", "EGP"): Decimal("48")})
    verdict = await _evaluate(
        salary,
        floors={
            ("USD", "YEAR"): 100000,
            ("EGP", "YEAR"): 10_000_000,
        },
        fx=fx,
    )
    assert verdict.outcome is SalaryOutcome.REJECT


async def test_the_verdict_carries_per_floor_detail() -> None:
    salary = _salary(min="100000", max="100000", currency="USD")
    fx = FakeFXProvider(rates={("USD", "EGP"): Decimal("48")})
    verdict = await _evaluate(
        salary,
        floors={("USD", "YEAR"): 100000, ("EGP", "YEAR"): 10_000_000},
        fx=fx,
    )
    by_currency = {result.currency: result for result in verdict.floors}
    assert by_currency["USD"].outcome is SalaryOutcome.ELIGIBLE
    assert by_currency["EGP"].outcome is SalaryOutcome.REJECT


def test_a_known_salary_is_untouched_by_the_policy() -> None:
    salary = _salary(min="100000")
    assert salary.state is SalaryState.SALARY_KNOWN
    assert salary.original.min == Money.of("100000", "USD")
    assert salary.original.currency == "USD"


async def test_the_floor_is_projected_on_the_postings_own_axis() -> None:
    """One assumptions axis for the posting and the floor (spec §3.5.2).

    The posting is annualized with the assumptions it was parsed under,
    so the floor must be annualized with those same assumptions.
    Comparing a posting projected on one schedule against a floor
    projected on another invents the difference between them.
    """
    assumptions = PeriodAssumptions(months_per_year=13)
    salary = _salary(min="260000", max="260000", assumptions=assumptions)
    assert salary.normalized.annual is not None
    assert salary.normalized.annual.min == Money.of("260000.00", "USD")
    verdict = await _evaluate(
        salary,
        floors={("USD", "MONTH"): 21000},
        fx=FakeFXProvider(),
    )
    # 21,000 a month over thirteen months is 273,000 - above the
    # posting. On the default twelve months the same floor would be
    # 252,000 and the posting would pass.
    assert verdict.outcome is SalaryOutcome.REJECT


async def test_floors_sharing_a_currency_make_one_fx_call() -> None:
    """A rate is fetched once per pair, not once per floor.

    Two floors in the same currency compare against the same market,
    so they share one rate - and share the `fetched_at` that decides
    whether that rate is stale, instead of disagreeing about it.
    """
    salary = _salary(min="100000", max="100000", currency="USD")
    fx = FakeFXProvider(rates={("USD", "EGP"): Decimal("48")})
    verdict = await _evaluate(
        salary,
        floors={("EGP", "MONTH"): 400_000, ("EGP", "YEAR"): 4_800_000},
        fx=fx,
    )
    assert verdict.outcome is SalaryOutcome.ELIGIBLE
    assert fx.calls == [("USD", "EGP")]


async def test_floors_in_different_currencies_get_one_rate_each() -> None:
    salary = _salary(min="100000", max="100000", currency="USD")
    fx = FakeFXProvider(
        rates={("USD", "EGP"): Decimal("48"), ("USD", "GBP"): Decimal("0.79")}
    )
    await _evaluate(
        salary,
        floors={("EGP", "YEAR"): 4_800_000, ("GBP", "YEAR"): 79_000},
        fx=fx,
    )
    assert fx.calls == [("USD", "EGP"), ("USD", "GBP")]


async def test_a_stale_rate_is_stale_for_every_floor_it_serves() -> None:
    salary = _salary(min="100000", max="100000", currency="USD")
    stale = NOW - timedelta(days=DEFAULT_MAX_RATE_AGE_DAYS + 1)
    fx = FakeFXProvider(
        rates={("USD", "EGP"): Decimal("48")},
        rate_timestamp=stale,
    )
    verdict = await _evaluate(
        salary,
        floors={("EGP", "MONTH"): 400_000, ("EGP", "YEAR"): 4_800_000},
        fx=fx,
    )
    assert verdict.outcome is SalaryOutcome.STALE
    assert fx.calls == [("USD", "EGP")]
