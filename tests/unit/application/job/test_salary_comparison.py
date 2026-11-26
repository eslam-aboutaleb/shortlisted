"""The ten salary golden cases use fixture rates and an injected clock."""

from decimal import Decimal

import pytest
from tests.unit.domain.job.test_salary_policy import NOW, FakeFXProvider

from app.application.job.salary_comparison import SalaryComparisonPolicy, compare_salary
from app.domain.common.clock import FrozenClock
from app.domain.common.money import Money, SalaryPeriod
from app.domain.job.salary import SalaryInfo
from app.domain.job.salary_parser import ParsedSalary

pytestmark = pytest.mark.unit


def salary(low, high=None, currency="USD", period="YEAR", raw="base pay"):
    return SalaryInfo.from_parsed(
        ParsedSalary(
            min=Money.of(low, currency),
            max=Money.of(high, currency) if high else None,
            currency=currency,
            period=SalaryPeriod(period),
            raw_text=raw,
        )
    )


@pytest.mark.parametrize(
    ("posting", "rates", "basis", "expected"),
    [
        (salary(36000), {}, "UNKNOWN", "PASSES_CONFIRMED"),
        (salary(24000, 24000), {}, "UNKNOWN", "BELOW_MINIMUM"),
        (salary(20000, 60000), {}, "UNKNOWN", "POSSIBLY_MATCHES"),
        (
            salary(100000, 100000, "EGP", "MONTH"),
            {("EGP", "USD"): Decimal(".02")},
            "UNKNOWN",
            "BELOW_MINIMUM",
        ),
        (salary(140000), {}, "UNKNOWN", "PASSES_CONFIRMED"),
        (None, {}, "UNKNOWN", "UNKNOWN"),
        (salary(100000, 100000, "EGP", "MONTH"), {}, "UNKNOWN", "UNKNOWN"),
        (salary(60000, raw="gross base pay"), {}, "NET", "UNKNOWN"),
        (salary(20, 30, period="HOUR"), {}, "UNKNOWN", "PASSES_CONFIRMED"),
        (salary(50000, currency="ZZZ"), {}, "UNKNOWN", "UNKNOWN"),
    ],
)
async def test_salary_golden_cases(posting, rates, basis, expected):
    policy = SalaryComparisonPolicy(
        Decimal("3000"), "USD", SalaryPeriod.MONTH, tax_basis=basis
    )
    result = await compare_salary(
        posting, policy, fx=FakeFXProvider(rates=rates), clock=FrozenClock(NOW)
    )
    assert result.classification == expected
    assert result.accepted == (expected != "BELOW_MINIMUM")


async def test_unknown_fx_is_labeled_and_never_compared_as_zero():
    result = await compare_salary(
        salary(100000, currency="EGP", period="MONTH"),
        SalaryComparisonPolicy(
            Decimal(3000), "USD", SalaryPeriod.MONTH, unknown_handling="EXCLUDE"
        ),
        fx=FakeFXProvider(),
        clock=FrozenClock(NOW),
    )
    assert result.classification == "UNKNOWN"
    assert result.accepted is False
    assert result.reason == "fx_rate_unavailable"


@pytest.mark.parametrize("rate", [Decimal("-1"), Decimal("0")])
async def test_invalid_fx_never_becomes_a_comparable_salary(rate):
    result = await compare_salary(
        salary(100000, currency="EGP", period="MONTH"),
        SalaryComparisonPolicy(Decimal(3000), "USD", SalaryPeriod.MONTH),
        fx=FakeFXProvider(rates={("EGP", "USD"): rate}),
        clock=FrozenClock(NOW),
    )
    assert result.classification == "UNKNOWN"
    assert result.reason == "fx_rate_invalid"


async def test_rounding_cannot_promote_a_below_floor_salary_to_confirmed():
    result = await compare_salary(
        salary("149999.9999", "149999.9999", "EGP"),
        SalaryComparisonPolicy(Decimal("3000"), "USD", SalaryPeriod.YEAR),
        fx=FakeFXProvider(rates={("EGP", "USD"): Decimal(".02")}),
        clock=FrozenClock(NOW),
    )
    assert result.classification == "BELOW_MINIMUM"
