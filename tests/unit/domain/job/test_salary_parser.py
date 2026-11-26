"""Free-text salary parsing (spec §3.5.3): the never-a-wrong-guess rule.

Every case in the table is a real-world posting shape. Ambiguous and
malformed input must produce `None` plus a warning, never a guessed
figure: a wrong number silently breaks the salary floor filter.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.domain.common.money import Money, SalaryPeriod
from app.domain.job.salary_parser import (
    ParsedSalary,
    parse_salary_detailed,
    parse_salary_text,
)

pytestmark = pytest.mark.unit


def _money(amount: str, currency: str) -> Money:
    return Money.of(amount, currency)


PARSE_CASES: list[tuple[str, dict[str, object] | None]] = [
    (
        "$90k–$120k",
        {
            "min": "90000",
            "max": "120000",
            "currency": "USD",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "$90k - $120k",
        {
            "min": "90000",
            "max": "120000",
            "currency": "USD",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "$90k—$120k",
        {
            "min": "90000",
            "max": "120000",
            "currency": "USD",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "between $90k and $120k",
        {
            "min": "90000",
            "max": "120000",
            "currency": "USD",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "90k to 120k USD",
        {
            "min": "90000",
            "max": "120000",
            "currency": "USD",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "£45,000 - £55,000 per annum",
        {
            "min": "45000",
            "max": "55000",
            "currency": "GBP",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "£45,000-£55,000 a year",
        {
            "min": "45000",
            "max": "55000",
            "currency": "GBP",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "EGP 25,000 monthly",
        {
            "min": "25000",
            "max": "25000",
            "currency": "EGP",
            "period": SalaryPeriod.MONTH,
        },
    ),
    (
        "EGP 25,000 / month",
        {
            "min": "25000",
            "max": "25000",
            "currency": "EGP",
            "period": SalaryPeriod.MONTH,
        },
    ),
    (
        "per month: EGP 25,000",
        {
            "min": "25000",
            "max": "25000",
            "currency": "EGP",
            "period": SalaryPeriod.MONTH,
        },
    ),
    (
        "€60,000 a year",
        {
            "min": "60000",
            "max": "60000",
            "currency": "EUR",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "€60,000 - €65,000 per year",
        {
            "min": "60000",
            "max": "65000",
            "currency": "EUR",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "annual salary: $95,000",
        {
            "min": "95000",
            "max": "95000",
            "currency": "USD",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "$95k/year",
        {
            "min": "95000",
            "max": "95000",
            "currency": "USD",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "$1.2M",
        {
            "min": "1200000",
            "max": "1200000",
            "currency": "USD",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "$1.2M per year",
        {
            "min": "1200000",
            "max": "1200000",
            "currency": "USD",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "¥10M annually",
        {
            "min": "10000000",
            "max": "10000000",
            "currency": "JPY",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "₹12 LPA",
        {
            "min": "1200000",
            "max": "1200000",
            "currency": "INR",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "₹12 lakh per annum",
        {
            "min": "1200000",
            "max": "1200000",
            "currency": "INR",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "₩50,000,000/year",
        {
            "min": "50000000",
            "max": "50000000",
            "currency": "KRW",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "CHF 120k",
        {
            "min": "120000",
            "max": "120000",
            "currency": "CHF",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "AED 300,000 annually",
        {
            "min": "300000",
            "max": "300000",
            "currency": "AED",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "SGD 80,000",
        {
            "min": "80000",
            "max": "80000",
            "currency": "SGD",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "DKK 40,000 / month",
        {
            "min": "40000",
            "max": "40000",
            "currency": "DKK",
            "period": SalaryPeriod.MONTH,
        },
    ),
    (
        "RMB 100,000",
        {
            "min": "100000",
            "max": "100000",
            "currency": "CNY",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "CN¥100,000",
        {
            "min": "100000",
            "max": "100000",
            "currency": "CNY",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "US$90,000",
        {
            "min": "90000",
            "max": "90000",
            "currency": "USD",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "CA$90,000",
        {
            "min": "90000",
            "max": "90000",
            "currency": "CAD",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "A$90,000",
        {
            "min": "90000",
            "max": "90000",
            "currency": "AUD",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "HK$90,000",
        {
            "min": "90000",
            "max": "90000",
            "currency": "HKD",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "up to $80/hour",
        {"min": None, "max": "80", "currency": "USD", "period": SalaryPeriod.HOUR},
    ),
    (
        "up to $80 per hour",
        {"min": None, "max": "80", "currency": "USD", "period": SalaryPeriod.HOUR},
    ),
    (
        "$25/hr",
        {"min": "25", "max": "25", "currency": "USD", "period": SalaryPeriod.HOUR},
    ),
    (
        "hourly pay: $15 - $20",
        {"min": "15", "max": "20", "currency": "USD", "period": SalaryPeriod.HOUR},
    ),
    (
        "hourly: $15-$20",
        {"min": "15", "max": "20", "currency": "USD", "period": SalaryPeriod.HOUR},
    ),
    (
        "$50,000 daily",
        {"min": "50000", "max": "50000", "currency": "USD", "period": SalaryPeriod.DAY},
    ),
    (
        "$1,500 per week",
        {"min": "1500", "max": "1500", "currency": "USD", "period": SalaryPeriod.WEEK},
    ),
    (
        "$2,000 weekly",
        {"min": "2000", "max": "2000", "currency": "USD", "period": SalaryPeriod.WEEK},
    ),
    (
        "at least $70,000",
        {"min": "70000", "max": None, "currency": "USD", "period": SalaryPeriod.YEAR},
    ),
    (
        "from $90,000",
        {"min": "90000", "max": None, "currency": "USD", "period": SalaryPeriod.YEAR},
    ),
    (
        "$90,000+",
        {"min": "90000", "max": None, "currency": "USD", "period": SalaryPeriod.YEAR},
    ),
    (
        "$90,000 or more",
        {"min": "90000", "max": None, "currency": "USD", "period": SalaryPeriod.YEAR},
    ),
    (
        "40k EUR + bonus (bonus not guaranteed)",
        {
            "min": "40000",
            "max": "40000",
            "currency": "EUR",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "base $90k + uncapped bonus",
        {
            "min": "90000",
            "max": "90000",
            "currency": "USD",
            "period": SalaryPeriod.YEAR,
            "bonus_raw": "uncapped bonus",
        },
    ),
    (
        "$90,000 + $5,000 bonus",
        {
            "min": "90000",
            "max": "90000",
            "currency": "USD",
            "period": SalaryPeriod.YEAR,
            "bonus": "5000",
        },
    ),
    (
        "$50,000 - $60,000 (plus equity)",
        {
            "min": "50000",
            "max": "60000",
            "currency": "USD",
            "period": SalaryPeriod.YEAR,
            "equity_raw": "equity",
        },
    ),
    (
        "$90k + 10% bonus + equity",
        {
            "min": "90000",
            "max": "90000",
            "currency": "USD",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "€55,000 - €65,000 plus 10% bonus",
        {
            "min": "55000",
            "max": "65000",
            "currency": "EUR",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "100000",
        {
            "min": "100000",
            "max": "100000",
            "currency": "USD",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "100,000.00",
        {
            "min": "100000.00",
            "max": "100000.00",
            "currency": "USD",
            "period": SalaryPeriod.YEAR,
        },
    ),
    (
        "$90,000.50",
        {
            "min": "90000.50",
            "max": "90000.50",
            "currency": "USD",
            "period": SalaryPeriod.YEAR,
        },
    ),
]

AMBIGUOUS_CASES: list[str] = [
    "competitive",
    "competitive salary",
    "Competitive",
    "negotiable",
    "DOE",
    "depends on experience",
    "commensurate with experience",
    "TBD",
    "salary not disclosed",
    "not disclosed",
    "market rate",
    "market",
    "",
    "   ",
    "$",
    "k",
    "up to",
    "per hour",
    "total comp $200k",
    "total compensation: $200k",
    "$90k USD per year and €80k EUR per year",
    "$90k per hour per month",
    "bi-weekly $2,000",
    "biweekly $2,000",
    "semi-monthly $4,000",
    "$90k - $120k - $150k",
    "5 years",
    "3 days",
    "10% of salary",
    "$90k - €80k",
]


@pytest.mark.parametrize(
    ("text", "expected"),
    PARSE_CASES,
    ids=[case[0] for case in PARSE_CASES],
)
def test_parse_salary_table(text: str, expected: dict[str, object]) -> None:
    result = parse_salary_detailed(text, default_currency="USD")
    salary = result.salary
    assert salary is not None, (
        f"expected a parse for {text!r}, got warnings {result.warnings}"
    )
    assert salary.currency == expected["currency"]
    assert salary.period == expected["period"]
    if expected.get("min") is None:
        assert salary.min is None
    else:
        assert salary.min == _money(str(expected["min"]), str(expected["currency"]))
    if expected.get("max") is None:
        assert salary.max is None
    else:
        assert salary.max == _money(str(expected["max"]), str(expected["currency"]))
    if "bonus" in expected:
        assert salary.bonus == _money(str(expected["bonus"]), str(expected["currency"]))
    if "bonus_raw" in expected:
        assert salary.bonus_raw == expected["bonus_raw"]
    if "equity_raw" in expected:
        assert salary.equity_raw == expected["equity_raw"]


@pytest.mark.parametrize("text", AMBIGUOUS_CASES, ids=lambda text: text)
def test_ambiguous_and_malformed_yield_none_with_a_warning(text: str) -> None:
    result = parse_salary_detailed(text, default_currency="USD")
    assert result.salary is None, f"expected None for {text!r}"
    assert result.warnings, f"expected a warning for {text!r}"


def test_no_default_currency_and_no_currency_in_text_yields_none() -> None:
    result = parse_salary_detailed("100000")
    assert result.salary is None
    assert result.warnings


def test_default_currency_is_used_when_text_has_none() -> None:
    salary = parse_salary_text("100000", default_currency="EGP")
    assert salary is not None
    assert salary.currency == "EGP"
    assert salary.min == _money("100000", "EGP")


def test_parses_crore() -> None:
    salary = parse_salary_text("₹1 crore")
    assert salary is not None
    assert salary.currency == "INR"
    assert salary.min == _money("10000000", "INR")


def test_parses_european_decimal_separator() -> None:
    salary = parse_salary_text("€60.500,00 a year", default_currency="EUR")
    assert salary is not None
    assert salary.min == _money("60500.00", "EUR")


def test_currency_mentioned_away_from_the_amount_is_used() -> None:
    salary = parse_salary_text("paid in USD. the base pay is 100000 per year.")
    assert salary is not None
    assert salary.currency == "USD"
    assert salary.min == _money("100000", "USD")


def test_currencies_mentioned_away_from_the_amount_conflict() -> None:
    result = parse_salary_detailed(
        "paid in USD or EUR. the base pay is 100000 per year."
    )
    assert result.salary is None
    assert any("conflicting" in warning.lower() for warning in result.warnings)


def test_mentioned_symbols_away_from_the_amount_conflict() -> None:
    result = parse_salary_detailed(
        "paid in US$, € or RMB. the base pay is 100000 per year."
    )
    assert result.salary is None
    assert any("conflicting" in warning.lower() for warning in result.warnings)


def test_lpa_cue_after_the_amount_sets_the_period() -> None:
    salary = parse_salary_text("10 (lpa)", default_currency="INR")
    assert salary is not None
    assert salary.period is SalaryPeriod.YEAR


def test_default_period_is_year() -> None:
    salary = parse_salary_text("$90k")
    assert salary is not None
    assert salary.period is SalaryPeriod.YEAR


def test_conflicting_periods_are_ambiguous() -> None:
    result = parse_salary_detailed("$90k per hour and $120k per month")
    assert result.salary is None
    assert any("period" in warning.lower() for warning in result.warnings)


def test_bonus_is_excluded_from_the_comparable_base() -> None:
    salary = parse_salary_text("base $90k + uncapped bonus")
    assert salary is not None
    assert salary.min == _money("90000", "USD")
    assert salary.max == _money("90000", "USD")
    assert salary.bonus is None
    assert salary.bonus_raw == "uncapped bonus"


def test_bonus_amount_is_recorded_but_not_in_the_base() -> None:
    salary = parse_salary_text("$90,000 + $5,000 bonus")
    assert salary is not None
    assert salary.min == _money("90000", "USD")
    assert salary.max == _money("90000", "USD")
    assert salary.bonus == _money("5000", "USD")


def test_bonus_clauses_are_recorded_separately() -> None:
    salary = parse_salary_text("40k EUR + bonus (bonus not guaranteed)")
    assert salary is not None
    assert salary.bonus is None
    assert salary.bonus_raw is not None
    assert "bonus" in salary.bonus_raw


def test_percentage_bonus_is_recorded_but_not_paid_into_the_base() -> None:
    salary = parse_salary_text("€55,000 - €65,000 plus 10% bonus")
    assert salary is not None
    assert salary.min == _money("55000", "EUR")
    assert salary.max == _money("65000", "EUR")
    assert salary.bonus is None
    assert salary.bonus_raw is not None
    assert "10%" in salary.bonus_raw


def test_bonus_and_equity_are_both_recorded() -> None:
    salary = parse_salary_text("$90k + 10% bonus + equity")
    assert salary is not None
    assert salary.min == _money("90000", "USD")
    assert salary.bonus_raw is not None
    assert "10%" in salary.bonus_raw
    assert salary.equity_raw is not None
    assert "equity" in salary.equity_raw


def test_equity_is_recorded_separately() -> None:
    salary = parse_salary_text("$50,000 (plus equity)")
    assert salary is not None
    assert salary.equity_raw is not None
    assert "equity" in salary.equity_raw
    assert salary.min == _money("50000", "USD")


def test_bonus_only_disclosure_is_unknown() -> None:
    result = parse_salary_detailed("+ $5,000 bonus")
    assert result.salary is None
    assert result.warnings


def test_simple_api_returns_none_for_ambiguous_text() -> None:
    assert parse_salary_text("competitive") is None


def test_simple_api_returns_the_salary() -> None:
    salary = parse_salary_text("$90k–$120k")
    assert salary is not None
    assert salary.min == _money("90000", "USD")
    assert salary.max == _money("120000", "USD")


def test_parsed_salary_is_frozen() -> None:
    salary = parse_salary_text("$90k")
    assert salary is not None
    with pytest.raises(AttributeError):
        salary.min = _money("1", "USD")  # type: ignore[misc]


def test_parse_result_is_frozen() -> None:
    result = parse_salary_detailed("competitive")
    with pytest.raises(AttributeError):
        result.salary = None  # type: ignore[misc]


def test_range_is_sorted_when_stated_backwards() -> None:
    salary = parse_salary_text("$120k - $90k")
    assert salary is not None
    assert salary.min == _money("90000", "USD")
    assert salary.max == _money("120000", "USD")


def test_european_decimal_comma_is_a_decimal_point() -> None:
    salary = parse_salary_text("€45,50", default_currency="EUR")
    assert salary is not None
    assert salary.min == _money("45.50", "EUR")


def test_european_thousands_dot_is_a_grouping_separator() -> None:
    salary = parse_salary_text("€1.234", default_currency="EUR")
    assert salary is not None
    assert salary.min == _money("1234", "EUR")


def test_decimal_before_a_scale_suffix_stays_a_decimal() -> None:
    salary = parse_salary_text("$1.234M")
    assert salary is not None
    assert salary.min == _money("1234000", "USD")


def test_thousands_grouping_with_a_scale_suffix() -> None:
    salary = parse_salary_text("$1,234k")
    assert salary is not None
    assert salary.min == _money("1234000", "USD")


def test_malformed_number_yields_none() -> None:
    result = parse_salary_detailed("$1.2.3", default_currency="USD")
    assert result.salary is None
    assert result.warnings


def test_percentage_is_not_a_salary() -> None:
    result = parse_salary_detailed("10%", default_currency="USD")
    assert result.salary is None


def test_currency_is_uppercased() -> None:
    salary = parse_salary_text("egp 25,000 monthly")
    assert salary is not None
    assert salary.currency == "EGP"


def test_raw_text_is_preserved() -> None:
    salary = parse_salary_text("  $90k  ")
    assert salary is not None
    assert salary.raw_text == "  $90k  "


def test_detailed_result_exposes_warnings_tuple() -> None:
    result = parse_salary_detailed("competitive")
    assert isinstance(result.warnings, tuple)
    assert all(isinstance(warning, str) for warning in result.warnings)


def test_parsed_salary_defaults() -> None:
    parsed = ParsedSalary(
        min=None,
        max=None,
        currency=None,
        period=SalaryPeriod.UNKNOWN,
        raw_text=None,
    )
    assert parsed.bonus is None
    assert parsed.bonus_raw is None
    assert parsed.equity_raw is None


@pytest.mark.parametrize(
    ("text", "expected_min", "expected_max"),
    [
        ("$60-70k", "60000", "70000"),
        ("$60k-70k", "60000", "70000"),
        ("$60k to 70k", "60000", "70000"),
        ("50k to 70k", "50000", "70000"),
        ("$1-2M", "1000000", "2000000"),
        ("$120k-$90k", "90000", "120000"),
    ],
    ids=[
        "$60-70k",
        "$60k-70k",
        "$60k to 70k",
        "50k to 70k",
        "$1-2M",
        "$120k-$90k",
    ],
)
def test_a_shared_scale_suffix_bounds_the_whole_range(
    text: str, expected_min: str, expected_max: str
) -> None:
    """A trailing scale suffix is the frame of the whole range.

    "$60-70k" states one scale for both figures. Binding it to the last
    figure alone left the recorded floor at 60 while the ceiling read
    70,000 - a miscalibration, which is the fabrication this parser
    must never commit. A figure carrying its own suffix is never
    re-scaled, and a backwards range is still sorted.
    """
    salary = parse_salary_text(text, default_currency="USD")
    assert salary is not None, f"expected a parse for {text!r}"
    assert salary.min == _money(expected_min, "USD")
    assert salary.max == _money(expected_max, "USD")


@pytest.mark.parametrize(
    ("text", "expected_min", "expected_max"),
    [
        ("₹12-15 lakh", "1200000", "1500000"),
        ("₹1-2 crore", "10000000", "20000000"),
        ("₹12-15 lpa", "1200000", "1500000"),
    ],
    ids=["₹12-15 lakh", "₹1-2 crore", "₹12-15 lpa"],
)
def test_a_shared_lakh_or_crore_suffix_bounds_the_whole_range(
    text: str, expected_min: str, expected_max: str
) -> None:
    """A lakh/crore suffix binds both figures, and implies a year.

    "₹12-15 lakh" is 1,200,000 to 1,500,000 INR. The suffix also carries
    the cadence (lakh/crore figures are annual by convention), which the
    first figure inherits along with the scale.
    """
    salary = parse_salary_text(text)
    assert salary is not None, f"expected a parse for {text!r}"
    assert salary.currency == "INR"
    assert salary.period is SalaryPeriod.YEAR
    assert salary.min == _money(expected_min, "INR")
    assert salary.max == _money(expected_max, "INR")


def test_a_single_affixed_figure_is_never_rescaled() -> None:
    """One figure with its own suffix is the case that already worked."""
    salary = parse_salary_text("$90k")
    assert salary is not None
    assert salary.min == _money("90000", "USD")
    assert salary.max == _money("90000", "USD")


def test_from_x_to_y_keeps_the_ceiling() -> None:
    """ "from X to Y" is a range, not a floor: the ceiling is stated."""
    salary = parse_salary_text("from $60k to $70k")
    assert salary is not None
    assert salary.min == _money("60000", "USD")
    assert salary.max == _money("70000", "USD")


def test_from_a_single_figure_is_still_a_floor() -> None:
    salary = parse_salary_text("from $90,000")
    assert salary is not None
    assert salary.min == _money("90000", "USD")
    assert salary.max is None


def test_decimal_amounts_are_decimal() -> None:
    salary = parse_salary_text("$90k")
    assert salary is not None
    assert isinstance(salary.min.amount, Decimal)
