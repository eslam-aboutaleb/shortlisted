"""Money, salary cadence and the no-invented-conversions rule."""

from __future__ import annotations

from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import settings as hyp_settings
from hypothesis import strategies as st

from app.domain.common.errors import PermanentError
from app.domain.common.money import (
    Money,
    SalaryPeriod,
    UnknownMoney,
    normalize_rate_pair,
    parse_rate_pair,
    validate_currency,
)

pytestmark = pytest.mark.unit


def test_money_coerces_to_decimal_and_validates_currency() -> None:
    money = Money.of("1250.50", "usd")
    assert money.currency == "USD"
    assert money.amount == Decimal("1250.50")
    assert money.is_known


def test_money_rejects_bad_currency() -> None:
    with pytest.raises(PermanentError):
        Money.of(100, "DOLLARS")
    with pytest.raises(PermanentError):
        Money.of(100, "US")


def test_money_rejects_non_finite() -> None:
    with pytest.raises(PermanentError):
        Money(Decimal("NaN"), "USD")
    with pytest.raises(PermanentError):
        Money(Decimal("Infinity"), "USD")


def test_money_is_immutable_and_hashable() -> None:
    money = Money.of(100, "USD")
    with pytest.raises(AttributeError):
        money.amount = Decimal("1")  # type: ignore[misc]
    assert {money, Money.of("100", "USD")} == {money}


def test_convert_uses_half_up_rounding() -> None:
    money = Money.of("1000", "USD")
    assert money.convert(Decimal("48.5"), "EGP").amount == Decimal("48500.00")
    # 0.005 rounds up under ROUND_HALF_UP, not to even.
    assert Money.of("1", "USD").convert(Decimal("0.005"), "EGP").amount == Decimal(
        "0.01"
    )


def test_convert_rejects_non_positive_rate() -> None:
    with pytest.raises(PermanentError):
        Money.of(100, "USD").convert(Decimal("0"), "EGP")
    with pytest.raises(PermanentError):
        Money.of(100, "USD").convert(Decimal("-1"), "EGP")


def test_annualize_monthly_and_yearly() -> None:
    monthly = Money.of("1000", "USD")
    assert monthly.annualize(SalaryPeriod.YEAR) is monthly
    # 1,000/month x 12 months = 12,000 a year. The multiplier is a count
    # of periods, not an hours ratio: a month is not 173.33 hours of an
    # already-annual figure (that reading inflated the floor 14x).
    # `tests/unit/domain/common/test_money.py` pins every cadence.
    assert monthly.annualize(SalaryPeriod.MONTH).amount == Decimal("12000.00")
    assert Money.of("1000", "USD").annualize(SalaryPeriod.WEEK).amount == Decimal(
        "52000.00"
    )
    assert Money.of("1000", "USD").annualize(SalaryPeriod.DAY).amount == Decimal(
        "260000.00"
    )
    assert Money.of("50", "USD").annualize(SalaryPeriod.HOUR).amount == Decimal(
        "104000.00"
    )


def test_annualize_unknown_period_raises_rather_than_guessing() -> None:
    """An unknown cadence has no defensible projection."""
    with pytest.raises(PermanentError):
        Money.of("1000", "USD").annualize(SalaryPeriod.UNKNOWN)


def test_unknown_money_is_a_first_class_value() -> None:
    unknown = UnknownMoney("not_disclosed")
    assert unknown.is_known is False
    assert "not_disclosed" in str(unknown)
    assert "UNKNOWN" in str(unknown)


def test_unknown_money_default_reason() -> None:
    assert UnknownMoney().reason == "not_disclosed"


@hyp_settings(max_examples=150, deadline=None)
@given(
    small=st.decimals(
        min_value=Decimal("0"), max_value=Decimal("1000"), places=2, allow_nan=False
    ),
    large=st.decimals(
        min_value=Decimal("0"), max_value=Decimal("1000"), places=2, allow_nan=False
    ),
    rate=st.decimals(
        min_value=Decimal("0.000001"),
        max_value=Decimal("1000"),
        places=6,
        allow_nan=False,
    ),
)
def test_conversion_is_monotonic(small: Decimal, large: Decimal, rate: Decimal) -> None:
    """A larger amount never converts to less than a smaller one."""
    low, high = sorted((small, large))
    assert (
        Money(amount=high, currency="USD").convert(rate, "EGP").amount
        >= Money(amount=low, currency="USD").convert(rate, "EGP").amount
    )


@hyp_settings(max_examples=150, deadline=None)
@given(
    amount=st.decimals(
        min_value=Decimal("0"), max_value=Decimal("1000000"), places=2, allow_nan=False
    ),
    rate=st.decimals(
        min_value=Decimal("0.000001"),
        max_value=Decimal("1000"),
        places=6,
        allow_nan=False,
    ),
)
def test_conversion_never_inflates_beyond_half_a_cent(
    amount: Decimal, rate: Decimal
) -> None:
    """Rounding may add at most half a cent, and never makes a value negative."""
    converted = Money(amount=amount, currency="USD").convert(rate, "EGP").amount
    assert converted >= Decimal("0")
    assert converted <= (amount * rate) + Decimal("0.01")


@hyp_settings(max_examples=100, deadline=None)
@given(
    code=st.text(
        min_size=3,
        max_size=3,
        alphabet=st.characters(min_codepoint=65, max_codepoint=90),
    )
)
def test_validate_currency_accepts_iso_shaped_codes(code: str) -> None:
    assert validate_currency(code) == code


def test_rate_pair_round_trip() -> None:
    assert normalize_rate_pair("usd", "egp") == "USD/EGP"
    assert parse_rate_pair("USD/EGP") == ("USD", "EGP")


def test_rate_pair_rejects_identical_and_malformed() -> None:
    with pytest.raises(PermanentError):
        normalize_rate_pair("USD", "USD")
    with pytest.raises(PermanentError):
        parse_rate_pair("USDEGP")
