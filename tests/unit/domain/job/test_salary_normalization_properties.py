"""Property-based tests for salary normalisation (spec §8, §3.5.2).

`test_salary.py` asserts the projections a human worked out by hand.
This file asserts the rules those examples were drawn from, over inputs
nobody worked out, because the rules are what the pipeline relies on:

* **an open-ended range never invents a bound.** `$90,000+` discloses a
  floor and nothing else. If normalisation filled in a ceiling - even
  with the floor itself - the salary floor filter would compare against
  a number the posting never stated.
* **no invented conversion.** Normalisation only multiplies and
  divides by the documented cadence assumptions; a conversion only ever
  happens with a rate the caller passed in, and it changes the currency
  to exactly the requested one.
* **rounding is bounded.** Every projection rounds half-up to cents, so
  the error against the exact figure is at most half a cent - and the
  monthly view, which is a division of an already-rounded annual
  figure, stays within twelve half-cents of it.
* **serialisation is lossless.** `to_dict`/`from_dict` is the boundary
  the database and the API cross, so a figure must survive it byte for
  byte.

Amounts are drawn with at most twelve integer digits and at most two
decimal places on purpose: that keeps every product and quotient inside
the 28-digit `Decimal` context, so these properties are about the
normalisation rules rather than about the parser's known
`InvalidOperation` defect (`test_salary_parser_properties.py`).

Invisible and non-Latin characters are written as `\\u` escapes, never as
literals, for the reason recorded in `docs/architecture.md` Hazards.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from app.domain.common.errors import PermanentError
from app.domain.common.money import Money, SalaryPeriod
from app.domain.job.salary import (
    DEFAULT_PERIOD_ASSUMPTIONS,
    MoneyRange,
    OriginalSalary,
    PeriodAssumptions,
    SalaryInfo,
    SalaryState,
)
from app.domain.job.salary_parser import ParsedSalary
from app.domain.ports import FXRate

pytestmark = pytest.mark.unit

# `deadline=None` because a 200 ms/example default makes a property
# suite flaky on a loaded machine, and a flaky default gate is worse
# than a slow one. `derandomize=True` with `database=None` makes every
# run identical and writes nothing to `.hypothesis/`. No health check is
# suppressed anywhere in this file.
_GIVEN = settings(
    max_examples=100,
    deadline=None,
    derandomize=True,
    database=None,
)

_CENTS = Decimal("0.01")
#: The most a half-up rounding to cents can move a figure.
_HALF_CENT = Decimal("0.005")

_PERIODS: tuple[SalaryPeriod, ...] = (
    SalaryPeriod.HOUR,
    SalaryPeriod.DAY,
    SalaryPeriod.WEEK,
    SalaryPeriod.MONTH,
    SalaryPeriod.YEAR,
)

_CURRENCIES: tuple[str, ...] = ("USD", "EGP", "EUR", "GBP", "JPY", "INR")

#: At most twelve integer digits, at most two decimals, positive or zero.
#: Built as a whole number plus a two-digit fraction rather than through
#: `Decimal.quantize`, so the strategy generates only the exact
#: representations it intends.
_amounts = st.builds(
    lambda whole, cents: Decimal(f"{whole}.{cents:02d}"),
    st.integers(min_value=0, max_value=10**12 - 1),
    st.integers(min_value=0, max_value=99),
)

#: Negative figures are representable in `Money` even though the parser
#: cannot produce one; the projections must not lose the sign either.
_signed_amounts = st.one_of(_amounts, _amounts.map(lambda d: -d))
_optional_amounts = st.one_of(st.none(), _amounts)
_periods = st.sampled_from(_PERIODS)
_currencies = st.sampled_from(_CURRENCIES)


def _parsed(
    *,
    min: Money | None,
    max: Money | None,
    currency: str,
    period: SalaryPeriod,
    raw_text: str | None = None,
    bonus: Money | None = None,
    equity_raw: str | None = None,
) -> ParsedSalary:
    return ParsedSalary(
        min=min,
        max=max,
        currency=currency,
        period=period,
        raw_text=raw_text,
        bonus=bonus,
        equity_raw=equity_raw,
    )


def _info(
    min: Money | None,
    max: Money | None,
    currency: str,
    period: SalaryPeriod,
    **kwargs: object,
) -> SalaryInfo:
    return SalaryInfo.from_parsed(
        _parsed(min=min, max=max, currency=currency, period=period, **kwargs)  # type: ignore[arg-type]
    )


def _rate(base: str, quote: str, rate: Decimal) -> FXRate:
    observed = datetime(2026, 1, 15, tzinfo=UTC)
    return FXRate(
        base=base,
        quote=quote,
        rate=rate,
        rate_timestamp=observed,
        source="property-test",
        fetched_at=observed,
    )


def _range_is(rng: MoneyRange | None, min: Money | None, max: Money | None) -> bool:
    return rng is not None and rng.min == min and rng.max == max


# --------------------------------------------------------------------------
# Rule: an open-ended range never invents a bound.
# --------------------------------------------------------------------------


@given(
    min=_optional_amounts,
    max=_optional_amounts,
    currency=_currencies,
    period=_periods,
)
@_GIVEN
def test_normalisation_never_invents_a_bound(
    min: Decimal | None, max: Decimal | None, currency: str, period: SalaryPeriod
) -> None:
    """Rule: a missing bound stays missing in every derived figure.

    `min` is `None` exactly when the posting stated a floor only, and
    that `None` must survive projection to annual, projection to monthly
    and conversion to another currency. A ceiling materialised out of a
    floor would be a bound the posting never disclosed - and the floor
    filter in `salary_policy` rejects on `max`, so an invented ceiling
    would reject a posting that qualifies.
    """
    info = _info(
        Money.of(min, currency) if min is not None else None,
        Money.of(max, currency) if max is not None else None,
        currency,
        period,
    )
    annual = info.normalized.annual
    monthly = info.normalized.monthly
    converted = info.with_conversions(
        egp_rate=_rate(currency, "EGP", Decimal("48.5")),
        usd_rate=_rate(currency, "USD", Decimal("1")),
    )
    if min is None and max is None:
        # Nothing disclosed projects to nothing, in either currency.
        assert annual is None
        assert monthly is None
        for view in (converted.converted.egp, converted.converted.usd):
            assert view is not None
            assert view.annual is None
            assert view.monthly is None
        return

    assert annual is not None and monthly is not None
    assert (annual.min is None) is (info.original.min is None)
    assert (annual.max is None) is (info.original.max is None)
    assert (monthly.min is None) is (info.original.min is None)
    assert (monthly.max is None) is (info.original.max is None)

    for view in (converted.converted.egp, converted.converted.usd):
        assert view is not None and view.annual is not None and view.monthly is not None
        assert (view.annual.min is None) is (info.original.min is None)
        assert (view.annual.max is None) is (info.original.max is None)
        assert (view.monthly.min is None) is (info.original.min is None)
        assert (view.monthly.max is None) is (info.original.max is None)


@given(min=_optional_amounts, max=_optional_amounts, currency=_currencies)
@_GIVEN
def test_a_range_with_no_amounts_has_no_projection(
    min: Decimal | None, max: Decimal | None, currency: str
) -> None:
    """Rule: nothing disclosed projects to nothing.

    An all-`None` range must not normalise to a zero range: zero is a
    figure, and a zero figure reads as "this posting pays nothing"
    instead of "this posting says nothing".
    """
    info = _info(
        Money.of(min, currency) if min is not None else None,
        Money.of(max, currency) if max is not None else None,
        currency,
        SalaryPeriod.YEAR,
    )
    empty = min is None and max is None
    assert (info.normalized.annual is None) is empty
    assert (info.normalized.monthly is None) is empty


# --------------------------------------------------------------------------
# Rule: normalisation is exact arithmetic plus bounded rounding, and it
# never changes the currency.
# --------------------------------------------------------------------------


@given(
    amount=_amounts,
    currency=_currencies,
    period=_periods,
)
@_GIVEN
def test_annual_is_the_amount_times_the_documented_multiplier(
    amount: Decimal, currency: str, period: SalaryPeriod
) -> None:
    """Rule: the annual figure is exactly `amount * annual_multiplier`.

    No hidden factor, and the direction is exact: with an amount of at
    most two decimals and an integer multiplier the product keeps two
    decimals, so the quantisation cannot move it at all.
    """
    info = _info(Money.of(amount, currency), None, currency, period)
    annual = info.normalized.annual
    assert annual is not None and annual.min is not None
    multiplier = DEFAULT_PERIOD_ASSUMPTIONS.annual_multiplier(period)
    assert annual.min.amount == (amount * multiplier).quantize(_CENTS)
    assert annual.min.currency == currency
    assert annual.max is None


@given(amount=_amounts, currency=_currencies, period=_periods)
@_GIVEN
def test_monthly_is_the_annual_figure_divided_by_twelve(
    amount: Decimal, currency: str, period: SalaryPeriod
) -> None:
    """Rule: monthly is the annual figure over twelve months, to the cent.

    A monthly view derived from anything else would make two postings
    with the same annual pay compare differently depending on the
    cadence the posting happened to use.
    """
    info = _info(Money.of(amount, currency), None, currency, period)
    annual = info.normalized.annual
    monthly = info.normalized.monthly
    assert annual is not None and monthly is not None
    assert monthly.min is not None and annual.min is not None
    months = Decimal(DEFAULT_PERIOD_ASSUMPTIONS.months_per_year)
    assert abs(monthly.min.amount - annual.min.amount / months) <= _HALF_CENT
    assert monthly.min.currency == currency


@given(
    amount=_amounts,
    currency=_currencies,
    period=_periods,
    months_per_year=st.integers(min_value=1, max_value=24),
    days_per_year=st.integers(min_value=1, max_value=400),
)
@_GIVEN
def test_the_monthly_view_stays_within_rounding_of_twelve_months(
    amount: Decimal,
    currency: str,
    period: SalaryPeriod,
    months_per_year: int,
    days_per_year: int,
) -> None:
    """Rule: `monthly * 12` is within twelve half-cents of `annual`.

    The monthly view is a division of an already-rounded annual figure,
    so the round trip accumulates at most twelve half-cents - one cent
    per month. This is the bound, not equality, because claiming
    equality would be claiming the arithmetic rounds exactly.
    """
    assume(period in (SalaryPeriod.MONTH, SalaryPeriod.YEAR))
    assumptions = PeriodAssumptions(
        working_days_per_year=days_per_year,
        working_hours_per_year=days_per_year * 8,
        hours_per_day=8,
        months_per_year=months_per_year,
    )
    info = SalaryInfo.from_parsed(
        _parsed(
            min=Money.of(amount, currency),
            max=None,
            currency=currency,
            period=period,
        ),
        assumptions=assumptions,
    )
    annual = info.normalized.annual
    monthly = info.normalized.monthly
    assert annual is not None and monthly is not None
    assert annual.min is not None and monthly.min is not None
    divisor = Decimal(months_per_year)
    assert abs(monthly.min.amount * divisor - annual.min.amount) <= (
        _HALF_CENT * divisor
    )


@given(
    amount=_amounts,
    currency=_currencies,
)
@_GIVEN
def test_a_yearly_salary_is_unchanged_by_normalisation(
    amount: Decimal, currency: str
) -> None:
    """Rule: the YEAR multiplier is one, so an annual posting is untouched.

    The anchor for the whole projection: if normalisation changed a
    yearly figure, every comparison against a yearly floor would be
    measuring the projection rather than the posting.
    """
    info = _info(Money.of(amount, currency), None, currency, SalaryPeriod.YEAR)
    assert info.normalized.annual is not None
    assert info.normalized.annual.min == Money.of(amount, currency)
    assert info.original.min == Money.of(amount, currency)
    assert info.original.currency == currency


@given(amount=_amounts, currency=_currencies, period=_periods)
@_GIVEN
def test_normalisation_never_changes_the_currency(
    amount: Decimal, currency: str, period: SalaryPeriod
) -> None:
    """Rule: only `convert` changes a currency, and only to its target.

    Multiplication and division are not conversion. A currency that
    drifted during normalisation would be priced in a currency nobody
    quoted a rate for.
    """
    info = _info(Money.of(amount, currency), None, currency, period)
    for view in (info.normalized.annual, info.normalized.monthly):
        assert view is not None
        assert view.min is not None
        assert view.min.currency == currency


# --------------------------------------------------------------------------
# Rule: conversion uses the rate it was given, is bounded, and monotone.
# --------------------------------------------------------------------------


@given(
    low=_signed_amounts,
    high=_signed_amounts,
    currency=_currencies,
    target=st.sampled_from(("EGP", "USD", "EUR")),
    rate=st.decimals(
        min_value=Decimal("0.0001"),
        max_value=Decimal("1000"),
        places=4,
        allow_nan=False,
        allow_infinity=False,
    ),
)
@_GIVEN
def test_conversion_is_monotone_in_the_amount(
    low: Decimal,
    high: Decimal,
    currency: str,
    target: str,
    rate: Decimal,
) -> None:
    """Rule: `a <= b` implies `convert(a, r) <= convert(b, r)` for `r > 0`.

    A non-monotone conversion would let a higher salary land below a
    lower one, so the floor filter's answer would depend on rounding
    rather than on the posting.
    """
    assume(low <= high)
    converted_low = Money.of(low, currency).convert(rate, target)
    converted_high = Money.of(high, currency).convert(rate, target)
    assert converted_low.amount <= converted_high.amount
    assert converted_low.currency == converted_high.currency == target


@given(
    amount=_signed_amounts,
    currency=_currencies,
    target=st.sampled_from(("EGP", "USD", "EUR")),
    rate=st.decimals(
        min_value=Decimal("0.0001"),
        max_value=Decimal("1000"),
        places=4,
        allow_nan=False,
        allow_infinity=False,
    ),
)
@_GIVEN
def test_conversion_is_within_half_a_cent_of_the_exact_figure(
    amount: Decimal, currency: str, target: str, rate: Decimal
) -> None:
    """Rule: a converted figure is within half a cent of `amount * rate`.

    That is the whole error budget of `ROUND_HALF_UP` to cents. A larger
    drift would mean the conversion is not the rate times the amount.
    """
    converted = Money.of(amount, currency).convert(rate, target)
    assert abs(converted.amount - amount * rate) <= _HALF_CENT
    assert converted.currency == target


@given(amount=_signed_amounts, currency=_currencies)
@_GIVEN
def test_a_negative_figure_keeps_its_sign_through_the_projection(
    amount: Decimal, currency: str
) -> None:
    """Rule: normalisation must not turn a negative into a positive.

    The parser cannot state a negative amount, but a `MoneyRange` can
    carry one and every projection has to preserve it: a sign flip would
    turn a clawback into a salary.
    """
    assume(amount < 0)
    info = _info(Money.of(amount, currency), None, currency, SalaryPeriod.HOUR)
    for view in (info.normalized.annual, info.normalized.monthly):
        assert view is not None and view.min is not None
        assert view.min.amount < 0


@pytest.mark.parametrize("rate", [Decimal("0"), Decimal("-1"), Decimal("-0.0001")])
def test_a_non_positive_rate_is_refused(rate: Decimal) -> None:
    """Rule: no invented conversions - a non-positive rate is refused.

    A zero or negative rate would produce a zero or inverted salary
    rather than an absent conversion, so `Money.convert` raises and the
    caller learns its rate is unusable.
    """
    with pytest.raises(PermanentError):
        Money.of("100", "USD").convert(rate, "EGP")


def test_an_unknown_cadence_has_no_projection() -> None:
    """Rule: `UNKNOWN` is refused rather than guessed (spec §3.5.2)."""
    with pytest.raises(PermanentError):
        DEFAULT_PERIOD_ASSUMPTIONS.annual_multiplier(SalaryPeriod.UNKNOWN)
    with pytest.raises(PermanentError):
        SalaryInfo.from_parsed(
            _parsed(
                min=Money.of("100", "USD"),
                max=None,
                currency="USD",
                period=SalaryPeriod.UNKNOWN,
            )
        )


# --------------------------------------------------------------------------
# Rule: an unknown salary stays unknown; nothing is fabricated.
# --------------------------------------------------------------------------


def test_an_unknown_salary_is_untouched_by_a_conversion() -> None:
    """Rule: `with_conversions` on an unknown figure is the identity.

    The conversion path must not be a way to manufacture a `SalaryInfo`
    out of nothing.
    """
    unknown = SalaryInfo()
    assert unknown.state is SalaryState.SALARY_UNKNOWN
    assert not unknown.is_known
    assert (
        unknown.with_conversions(
            egp_rate=_rate("USD", "EGP", Decimal("48.5")),
            usd_rate=_rate("USD", "USD", Decimal("1")),
            stale=False,
        )
        is unknown
    )


@given(amount=_amounts, currency=_currencies, period=_periods, stale=st.booleans())
@_GIVEN
def test_a_known_salary_never_becomes_unknown(
    amount: Decimal, currency: str, period: SalaryPeriod, stale: bool
) -> None:
    """Rule: only `SALARY_KNOWN` and `SALARY_STALE` are ever reachable here.

    A conversion - or the refusal to convert - may only move a figure
    between those two states. Losing the figure along the way would turn
    a disclosed salary into `SALARY_UNKNOWN`.
    """
    info = _info(Money.of(amount, currency), None, currency, period)
    converted = info.with_conversions(stale=stale)
    assert converted.state in (SalaryState.SALARY_KNOWN, SalaryState.SALARY_STALE)
    assert converted.state is (
        SalaryState.SALARY_STALE if stale else SalaryState.SALARY_KNOWN
    )
    assert converted.original.min == Money.of(amount, currency)


@given(amount=_amounts, currency=_currencies, period=_periods)
@_GIVEN
def test_no_rate_means_no_converted_view(
    amount: Decimal, currency: str, period: SalaryPeriod
) -> None:
    """Rule: a missing rate yields no view - never a rate of one.

    Defaulting to 1:1 would publish a conversion nobody quoted.
    """
    info = _info(Money.of(amount, currency), None, currency, period)
    converted = info.with_conversions(egp_rate=None, usd_rate=None)
    assert converted.converted.egp is None
    assert converted.converted.usd is None
    assert converted.state is SalaryState.SALARY_KNOWN


# --------------------------------------------------------------------------
# Rule: serialisation is lossless.
# --------------------------------------------------------------------------


_RAW_TEXTS: tuple[str, ...] = (
    "$90k-$120k",
    "\u0645\u0628\u0644\u0631 90,000 \u062c\u0646\u064a\u0647",
    "paid in USD. the base pay is 100000 per year.",
    "  padded  ",
    "",
    "$0",
    "$" + "9" * 26,
)


#: One draw of a whole posting, so the round-trip property takes a
#: single argument instead of seven (and so every field is drawn from
#: the same pool the other properties use).
_SALARY_PAYLOAD: tuple[Any, ...] = (
    _optional_amounts,
    _optional_amounts,
    _currencies,
    _periods,
    _optional_amounts,
    st.sampled_from(_RAW_TEXTS),
    st.booleans(),
)


@given(payload=st.tuples(*_SALARY_PAYLOAD))
@_GIVEN
def test_a_salary_survives_the_dict_boundary(
    payload: tuple[
        Decimal | None, Decimal | None, str, SalaryPeriod, Decimal | None, str, bool
    ],
) -> None:
    """Rule: `from_dict(to_dict(x)) == x`, including bonus and raw text.

    This is the boundary the database and the API cross, so any figure
    that changes there is a figure the pipeline lost. Raw text is part
    of the payload because the review screen shows the posting's own
    wording next to the parsed number.
    """
    min, max, currency, period, bonus, raw_text, stale = payload
    info = _info(
        Money.of(min, currency) if min is not None else None,
        Money.of(max, currency) if max is not None else None,
        currency,
        period,
        raw_text=raw_text,
        bonus=Money.of(bonus, currency) if bonus is not None else None,
        equity_raw="equity" if raw_text else None,
    )
    if stale:
        info = info.with_conversions(
            egp_rate=_rate(currency, "EGP", Decimal("48.5")),
            usd_rate=_rate(currency, "USD", Decimal("1")),
            stale=True,
        )
    restored = SalaryInfo.from_dict(info.to_dict())
    assert restored == info


@given(raw_text=st.sampled_from(_RAW_TEXTS))
@_GIVEN
def test_an_unknown_salary_survives_the_dict_boundary(raw_text: str) -> None:
    """Rule: the unknown case round-trips as unknown, not as a figure."""
    info = SalaryInfo(original=OriginalSalary(raw_text=raw_text))
    assert info.state is SalaryState.SALARY_UNKNOWN
    restored = SalaryInfo.from_dict(info.to_dict())
    assert restored == info


# --------------------------------------------------------------------------
# Rule: the projection is a pure function of the figure.
# --------------------------------------------------------------------------


@given(
    min=_optional_amounts,
    max=_optional_amounts,
    currency=_currencies,
    period=_periods,
    assumptions=st.sampled_from(
        (
            DEFAULT_PERIOD_ASSUMPTIONS,
            PeriodAssumptions(
                working_days_per_year=240,
                working_hours_per_year=1920,
                hours_per_day=8,
            ),
        )
    ),
)
@_GIVEN
def test_normalisation_is_deterministic(
    min: Decimal | None,
    max: Decimal | None,
    currency: str,
    period: SalaryPeriod,
    assumptions: PeriodAssumptions,
) -> None:
    """Rule: the same figure and assumptions project to the same numbers.

    No clock, no rate lookup, no ambient state: a re-import of the same
    posting must not compute a different salary.
    """

    def build() -> SalaryInfo:
        return SalaryInfo.from_parsed(
            _parsed(
                min=Money.of(min, currency) if min is not None else None,
                max=Money.of(max, currency) if max is not None else None,
                currency=currency,
                period=period,
            ),
            assumptions=assumptions,
        )

    assert build() == build()


@given(
    days_per_year=st.integers(min_value=1, max_value=400),
    hours_per_day=st.integers(min_value=1, max_value=24),
)
@_GIVEN
def test_inconsistent_period_assumptions_are_refused(
    days_per_year: int, hours_per_day: int
) -> None:
    """Rule: an assumption set that does not close is refused at construction.

    The multipliers are derived from these numbers, so an inconsistent
    set would project a day and an hour onto a year inconsistently - and
    the check happens where the assumptions are stated, not where they
    are used.
    """
    with pytest.raises(PermanentError):
        PeriodAssumptions(
            working_days_per_year=days_per_year,
            working_hours_per_year=days_per_year * hours_per_day + 1,
            hours_per_day=hours_per_day,
        )


@given(
    low=_amounts,
    high=_amounts,
    currency=_currencies,
    period=_periods,
)
@_GIVEN
def test_a_parsed_range_stays_ordered_through_normalisation(
    low: Decimal, high: Decimal, currency: str, period: SalaryPeriod
) -> None:
    """Rule: normalisation preserves the ordering of the bounds.

    The parser sorts, and the projection must not unsort: a monthly view
    whose ceiling sits below its floor would invert the comparison the
    floor filter makes. `from_parsed` trusts its input - ordering is the
    parser's job - so the property starts from an ordered range, which is
    what a successful parse always produces.
    """
    info = _info(
        Money.of(min(low, high), currency),
        Money.of(max(low, high), currency),
        currency,
        period,
    )
    for view in (info.normalized.annual, info.normalized.monthly):
        assert view is not None and view.min is not None and view.max is not None
        assert view.min.amount <= view.max.amount
        assert view.min.currency == view.max.currency == currency
