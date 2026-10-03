"""Salary value objects (spec §8) and the never-a-guess rule."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.domain.common.errors import PermanentError
from app.domain.common.money import Money, SalaryPeriod
from app.domain.job.salary import (
    DEFAULT_PERIOD_ASSUMPTIONS,
    ConvertedSalary,
    NormalizedSalary,
    OriginalSalary,
    PeriodAssumptions,
    SalaryInfo,
    SalaryState,
)

pytestmark = pytest.mark.unit


def test_salary_state_matches_the_db_check_constraint() -> None:
    assert {s.value for s in SalaryState} == {
        "SALARY_UNKNOWN",
        "SALARY_KNOWN",
        "SALARY_STALE",
    }


def test_salary_unknown_is_the_default() -> None:
    info = SalaryInfo()
    assert info.state is SalaryState.SALARY_UNKNOWN
    assert not info.is_known
    assert info.original.min is None
    assert info.original.max is None
    assert info.normalized.annual is None
    assert info.converted.egp is None
    assert info.converted.usd is None


def test_period_assumptions_defaults_are_documented() -> None:
    assumptions = DEFAULT_PERIOD_ASSUMPTIONS
    assert assumptions.working_days_per_year == 260
    assert assumptions.working_hours_per_year == 2080
    assert assumptions.hours_per_day == 8
    assert assumptions.weeks_per_year == 52
    assert assumptions.months_per_year == 12


def test_period_assumptions_reject_non_positive() -> None:
    with pytest.raises(PermanentError):
        PeriodAssumptions(working_days_per_year=0)
    with pytest.raises(PermanentError):
        PeriodAssumptions(working_hours_per_year=-1)


def test_period_assumptions_are_internally_consistent() -> None:
    assumptions = PeriodAssumptions(
        working_days_per_year=240,
        working_hours_per_year=1920,
        hours_per_day=8,
    )
    assert assumptions.working_days_per_year * assumptions.hours_per_day == (
        assumptions.working_hours_per_year
    )


def test_annual_multiplier_per_period() -> None:
    assumptions = DEFAULT_PERIOD_ASSUMPTIONS
    assert assumptions.annual_multiplier(SalaryPeriod.HOUR) == Decimal("2080")
    assert assumptions.annual_multiplier(SalaryPeriod.DAY) == Decimal("260")
    assert assumptions.annual_multiplier(SalaryPeriod.WEEK) == Decimal("52")
    assert assumptions.annual_multiplier(SalaryPeriod.MONTH) == Decimal("12")
    assert assumptions.annual_multiplier(SalaryPeriod.YEAR) == Decimal("1")


def test_annual_multiplier_unknown_period_raises() -> None:
    with pytest.raises(PermanentError):
        DEFAULT_PERIOD_ASSUMPTIONS.annual_multiplier(SalaryPeriod.UNKNOWN)


def test_from_parsed_annualizes_a_range() -> None:
    parsed = _parsed(
        min=Money.of("90000", "USD"),
        max=Money.of("120000", "USD"),
        period=SalaryPeriod.YEAR,
    )
    info = SalaryInfo.from_parsed(parsed)
    assert info.state is SalaryState.SALARY_KNOWN
    assert info.is_known
    assert info.original.min == Money.of("90000", "USD")
    assert info.original.max == Money.of("120000", "USD")
    assert info.normalized.annual is not None
    assert info.normalized.annual.min == Money.of("90000.00", "USD")
    assert info.normalized.annual.max == Money.of("120000.00", "USD")
    assert info.normalized.monthly is not None
    assert info.normalized.monthly.min == Money.of("7500.00", "USD")
    assert info.normalized.monthly.max == Money.of("10000.00", "USD")


def test_from_parsed_annualizes_hourly_using_assumptions() -> None:
    parsed = _parsed(
        min=Money.of("50", "USD"),
        max=Money.of("60", "USD"),
        period=SalaryPeriod.HOUR,
    )
    info = SalaryInfo.from_parsed(parsed)
    assert info.normalized.annual is not None
    assert info.normalized.annual.min == Money.of("104000.00", "USD")
    assert info.normalized.annual.max == Money.of("124800.00", "USD")


def test_from_parsed_annualizes_monthly() -> None:
    parsed = _parsed(
        min=Money.of("25000", "EGP"),
        max=Money.of("25000", "EGP"),
        period=SalaryPeriod.MONTH,
    )
    info = SalaryInfo.from_parsed(parsed)
    assert info.normalized.annual is not None
    assert info.normalized.annual.min == Money.of("300000.00", "EGP")
    assert info.normalized.monthly is not None
    assert info.normalized.monthly.min == Money.of("25000.00", "EGP")


def test_from_parsed_keeps_bonus_and_equity_separate() -> None:
    parsed = _parsed(
        min=Money.of("40000", "EUR"),
        max=Money.of("40000", "EUR"),
        period=SalaryPeriod.YEAR,
        bonus=Money.of("5000", "EUR"),
        equity_raw="10% equity",
    )
    info = SalaryInfo.from_parsed(parsed)
    assert info.bonus == Money.of("5000", "EUR")
    assert info.equity_raw == "10% equity"
    assert info.normalized.annual is not None
    assert info.normalized.annual.min == Money.of("40000.00", "EUR")


def test_with_conversions_applies_explicit_rates_with_provenance() -> None:
    parsed = _parsed(
        min=Money.of("100000", "USD"),
        max=Money.of("100000", "USD"),
        period=SalaryPeriod.YEAR,
    )
    info = SalaryInfo.from_parsed(parsed)
    egp_rate = _rate("USD", "EGP", Decimal("48.5"))
    usd_rate = _rate("USD", "USD", Decimal("1"))
    converted = info.with_conversions(egp_rate=egp_rate, usd_rate=usd_rate)
    assert converted.state is SalaryState.SALARY_KNOWN
    assert converted.converted.egp is not None
    assert converted.converted.egp.annual is not None
    assert converted.converted.egp.annual.min == Money.of("4850000.00", "EGP")
    assert converted.converted.usd is not None
    assert converted.converted.usd.annual is not None
    assert converted.converted.usd.annual.min == Money.of("100000.00", "USD")


def test_with_conversions_marks_stale_when_the_rate_is_stale() -> None:
    parsed = _parsed(
        min=Money.of("100000", "USD"),
        max=Money.of("100000", "USD"),
        period=SalaryPeriod.YEAR,
    )
    info = SalaryInfo.from_parsed(parsed)
    egp_rate = _rate("USD", "EGP", Decimal("48.5"))
    converted = info.with_conversions(egp_rate=egp_rate, usd_rate=None, stale=True)
    assert converted.state is SalaryState.SALARY_STALE
    assert converted.converted.egp is not None
    assert converted.converted.usd is None


def test_with_conversions_on_unknown_salary_is_a_noop() -> None:
    info = SalaryInfo()
    egp_rate = _rate("USD", "EGP", Decimal("48.5"))
    assert info.with_conversions(egp_rate=egp_rate) is info


def test_converted_salary_defaults_to_none() -> None:
    converted = ConvertedSalary()
    assert converted.egp is None
    assert converted.usd is None
    normalized = NormalizedSalary()
    assert normalized.annual is None
    assert normalized.monthly is None
    original = OriginalSalary()
    assert original.raw_text is None


def test_salary_info_round_trips_through_dict() -> None:
    parsed = _parsed(
        min=Money.of("90000", "USD"),
        max=Money.of("120000", "USD"),
        period=SalaryPeriod.YEAR,
        raw_text="$90k-$120k",
        bonus=Money.of("5000", "USD"),
        equity_raw="equity",
    )
    info = SalaryInfo.from_parsed(parsed)
    data = info.to_dict()
    restored = SalaryInfo.from_dict(data)
    assert restored == info


def test_period_assumptions_inconsistency_is_reported() -> None:
    with pytest.raises(PermanentError) as excinfo:
        PeriodAssumptions(
            working_days_per_year=240,
            working_hours_per_year=2000,
            hours_per_day=8,
        )
    assert "inconsistent" in str(excinfo.value)


def test_from_parsed_with_a_minimum_only() -> None:
    parsed = _parsed(
        min=Money.of("90000", "USD"),
        max=None,
        period=SalaryPeriod.YEAR,
    )
    info = SalaryInfo.from_parsed(parsed)
    assert info.original.max is None
    assert info.normalized.annual is not None
    assert info.normalized.annual.max is None
    assert info.normalized.monthly is not None
    assert info.normalized.monthly.max is None


def test_from_parsed_with_a_maximum_only() -> None:
    parsed = _parsed(
        min=None,
        max=Money.of("120000", "USD"),
        period=SalaryPeriod.YEAR,
    )
    info = SalaryInfo.from_parsed(parsed)
    assert info.original.min is None
    assert info.normalized.annual is not None
    assert info.normalized.annual.min is None


def test_from_parsed_with_no_amounts_has_no_projection() -> None:
    parsed = _parsed(min=None, max=None, period=SalaryPeriod.YEAR)
    info = SalaryInfo.from_parsed(parsed)
    assert info.original.min is None
    assert info.original.max is None
    assert info.normalized.annual is None
    assert info.normalized.monthly is None


def test_unknown_salary_round_trips_through_dict() -> None:
    info = SalaryInfo()
    restored = SalaryInfo.from_dict(info.to_dict())
    assert restored == info
    assert restored.state is SalaryState.SALARY_UNKNOWN


def test_converted_salary_round_trips_through_dict() -> None:
    parsed = _parsed(
        min=Money.of("100000", "USD"),
        max=Money.of("100000", "USD"),
        period=SalaryPeriod.YEAR,
    )
    info = SalaryInfo.from_parsed(parsed)
    converted = info.with_conversions(
        egp_rate=_rate("USD", "EGP", Decimal("48.5")),
        usd_rate=_rate("USD", "USD", Decimal("1")),
    )
    restored = SalaryInfo.from_dict(converted.to_dict())
    assert restored == converted
    assert restored.converted.egp is not None
    assert restored.converted.usd is not None


def test_from_dict_rejects_a_malformed_payload() -> None:
    with pytest.raises(PermanentError):
        SalaryInfo.from_dict({"original": "not-a-mapping"})


def test_from_dict_rejects_a_non_string_field() -> None:
    data = SalaryInfo().to_dict()
    data["equity_raw"] = 123
    with pytest.raises(PermanentError):
        SalaryInfo.from_dict(data)


def _parsed(
    *,
    min: Money | None,
    max: Money | None,
    period: SalaryPeriod,
    raw_text: str | None = None,
    bonus: Money | None = None,
    equity_raw: str | None = None,
) -> object:
    from app.domain.job.salary_parser import ParsedSalary

    return ParsedSalary(
        min=min,
        max=max,
        currency=(min or max).currency if (min or max) else None,
        period=period,
        raw_text=raw_text,
        bonus=bonus,
        equity_raw=equity_raw,
    )


def _rate(base: str, quote: str, rate: Decimal) -> object:
    from app.domain.ports import FXRate

    return FXRate(
        base=base,
        quote=quote,
        rate=rate,
        rate_timestamp=datetime(2024, 6, 1, tzinfo=UTC),
        source="test",
        fetched_at=datetime(2024, 6, 1, tzinfo=UTC) + timedelta(seconds=1),
    )
