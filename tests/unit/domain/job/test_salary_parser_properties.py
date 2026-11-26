"""Property-based tests for free-text salary parsing (spec §3.5.3).

`test_salary_parser.py` asserts the shapes a human thought of. This
file asserts the *rules* those examples were drawn from, over inputs
nobody thought of, so a counterexample is found rather than waited for.

The rules the module actually promises, in its own words:

* "returns a figure only when the text states one unambiguously" and
  "ambiguous and malformed input yields `None` plus a warning, never a
  guessed number, because a wrong figure silently defeats the salary
  floor filter";
* no invented currency (spec §8: "a salary that could not be resolved
  is `SALARY_UNKNOWN`, never a guess");
* bonus and equity are "stripped from the comparable base and recorded
  separately" - a hard filter must not be passable via a bonus;
* a range is ordered, so `min <= max` whatever order the text used.

Where the module has a documented limitation it is encoded as part of
the property rather than pretended away: PDF extraction returns RTL
runs in visual order (`docs/architecture.md` Hazards), so the parser
reads digits in the order it is given them and a visually reversed run
yields the reversed figure. That ordering is the extraction layer's to
own; the parser reporting the digits it was handed is the correct
behaviour, not a bug to be papered over.

Two rules are violated by `app.domain.job.salary_parser` today. Both
are recorded here as strict xfails carrying the minimized falsifying
example, so the gate stays green while the defect stays visible - a
strict xfail turns into a *failure* the day the domain code is fixed,
which is the opposite of suppressing it:

1. `parse_salary_detailed` is not total: an amount of 27 or more integer
   digits raises `decimal.InvalidOperation` out of `Decimal.quantize`
   (context precision 28) instead of answering `None` plus a warning.
2. One number written with a non-ASCII digit-grouping or decimal
   separator (`U+066C`, `U+066B`, `U+FF0C`, `U+FF0E`) is read as two
   numbers, so fifty thousand written the way an Egyptian posting
   writes it becomes a `0 - 50` range instead of `50,000` - precisely
   the "wrong figure" the module forbids, and the one that decides a
   salary floor.

Invisible and non-Latin characters are written as explicit `\\u` escapes
throughout, never as literals: a literal invisible character in a regex
is a documented silent data-erasing bug in this repo
(`docs/architecture.md` Hazards).
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal

import pytest
from hypothesis import Phase, assume, given, settings
from hypothesis import strategies as st

from app.domain.common.money import Money, SalaryPeriod, validate_currency
from app.domain.job.salary_parser import (
    parse_salary_detailed,
    parse_salary_text,
)

pytestmark = pytest.mark.unit

# --------------------------------------------------------------------------
# Settings
#
# `deadline=None`: Hypothesis' 200 ms/example default turns a loaded
# machine into a flaky suite, and the point of a property suite in the
# default gate is that it is not flaky. A deadline that fails
# intermittently is worse than a slow test.
# `derandomize=True` with `database=None`: every run explores the same
# examples and nothing is written to `.hypothesis/`, so a falsifying
# example in the log is the example you get again on the rerun. No
# health check is suppressed - a suppressed health check is how a
# property suite goes green while the bug is still there.
# `max_examples`: 100 for the grammar properties, 40 for the three
# strict-xfail ones. Every property here is a pure function over short
# strings, so the whole file costs ~3 s in the default gate; the budget
# buys exploration, not throughput.
# --------------------------------------------------------------------------
#: Both reasons name the defect and point at the deterministic minimized
#: example, so `pytest -rx` explains the xfail without this file.
DEFECT_SEPARATOR_REASON = (
    "DEFECT: the parser does not fold non-ASCII digit separators "
    "(U+066C, U+066B, U+FF0C, U+FF0E), so one number is read as two and "
    "the posting gets a wrong figure. Strict: fixing the parser fails "
    "this test."
)

DEFECT_OVERFLOW_REASON = (
    "DEFECT: Decimal.quantize raises InvalidOperation for an amount of "
    "27+ integer digits (context precision 28), so the parse raises "
    "instead of answering None + a warning. Strict: fixing the parser "
    "fails this test."
)

_GIVEN = settings(
    max_examples=100,
    deadline=None,
    derandomize=True,
    database=None,
)
_GIVEN_MEDIUM = settings(
    max_examples=100,
    deadline=None,
    derandomize=True,
    database=None,
)
#: The three strict-xfail properties below explore for 40 examples, then
#: shrink, then stop. `Phase.explain` is dropped because pytest's
#: assertion-rewriting explainer costs ~4 s per falsifying property and
#: its output is redundant here: the minimized example is pinned
#: deterministically in a separate non-property test, so the shrink
#: result has somewhere better to live than a log line.
_GIVEN_XFAIL = settings(
    max_examples=40,
    deadline=None,
    derandomize=True,
    database=None,
    phases=(Phase.generate, Phase.shrink),
)

#: An ISO-4217 code the parser accepts, written out here on purpose: the
#: "never an invented currency" property is only meaningful if the
#: expected set comes from the test, not from the module under test.
_ISO_CODES: tuple[str, ...] = (
    "AED",
    "AUD",
    "BDT",
    "BGN",
    "BRL",
    "CAD",
    "CHF",
    "CNY",
    "CRC",
    "CZK",
    "DKK",
    "EGP",
    "EUR",
    "GBP",
    "HKD",
    "HUF",
    "IDR",
    "ILS",
    "INR",
    "ISK",
    "JPY",
    "KHR",
    "KRW",
    "LKR",
    "MNT",
    "MXN",
    "MYR",
    "NGN",
    "NOK",
    "NZD",
    "PHP",
    "PKR",
    "PLN",
    "RON",
    "RUB",
    "SAR",
    "SEK",
    "SGD",
    "THB",
    "TRY",
    "TWD",
    "UAH",
    "USD",
    "VND",
    "ZAR",
)

#: Symbol -> currency, written out independently of the module's table.
_SYMBOLS: tuple[tuple[str, str], ...] = (
    ("$", "USD"),
    ("\u20ac", "EUR"),
    ("\u00a3", "GBP"),
    ("\u00a5", "JPY"),
    ("\u20b9", "INR"),
    ("\u20a9", "KRW"),
    ("\u20bd", "RUB"),
    ("\u20ba", "TRY"),
    ("\u20a6", "NGN"),
    ("\u20ab", "VND"),
    ("\u20b4", "UAH"),
    ("\u20aa", "ILS"),
    ("\u0e3f", "THB"),
    ("\u20b1", "PHP"),
    ("US$", "USD"),
    ("CA$", "CAD"),
    ("A$", "AUD"),
    ("NZ$", "NZD"),
    ("HK$", "HKD"),
    ("SG$", "SGD"),
    ("CN\u00a5", "CNY"),
)

#: Code aliases the parser folds onto a canonical code.
_ALIASES: tuple[tuple[str, str], ...] = (("RMB", "CNY"),)

#: Arabic-Indic digits are U+0660..U+0669.
_INDIC_ZERO = 0x0660

#: U+066C ARABIC THOUSANDS SEPARATOR and U+066B ARABIC DECIMAL
#: SEPARATOR; U+FF0C FULLWIDTH COMMA and U+FF0E FULLWIDTH FULL STOP.
_ARABIC_THOUSANDS = "\u066c"
_ARABIC_DECIMAL = "\u066b"
_FULLWIDTH_COMMA = "\uff0c"
_FULLWIDTH_STOP = "\uff0e"

#: Fragments a salary posting is actually made of, plus the ones that
#: break parsers: empty and whitespace-only, RTL and bidi controls,
#: Arabic-Indic digits, every currency spelling including wrong-case
#: codes, malformed amounts, scale suffixes, bare time nouns,
#: percentages, bonus/equity clauses, cadence hedges and separators. The
#: list is deliberately hostile: a strategy that only ever produces tidy
#: ASCII digits proves nothing about a parser whose input is a web page.
_FRAGMENTS: tuple[str, ...] = (
    "",
    " ",
    "   ",
    "\t",
    "\n",
    "\u00a0",
    "\u200f",
    "\u202e",
    "\u2066",
    "$",
    "\u20ac",
    "\u00a3",
    "\u20b9",
    "US$",
    "CA$",
    "CN\u00a5",
    "RMB",
    "rmb",
    "usd",
    "USD",
    "eGp",
    "EgP",
    "xyz",
    "ZAR",
    "90k",
    "1.2M",
    "1.234M",
    "1,234k",
    "120",
    "0",
    "000",
    "00",
    "12.5",
    "1.234",
    "50,000",
    "1,23",
    "\u0665\u0660\u066c\u0660\u0660\u0660",
    "\u0665\u0660\u066b\u0665",
    "\uff15\uff10\uff0c\uff10\uff10\uff10",
    "per year",
    "/ month",
    "hourly",
    "per annum",
    "a year",
    "lpa",
    "lakh",
    "crore",
    "years",
    "days",
    "hrs",
    "%",
    "bonus",
    "equity",
    "stock options",
    "shares",
    "plus",
    "and",
    "with",
    "including",
    "up to",
    "at least",
    "from",
    "or more",
    "bi-weekly",
    "semi-monthly",
    "total comp",
    "compensation",
    "-",
    "\u2013",
    "\u2014",
    "~",
    "\u2248",
    "+",
    "(",
    ")",
    ".",
    ",",
    "..",
    ",,",
    "competitive",
    "negotiable",
    "salary",
    "not disclosed",
    "\u0645\u0628\u0644\u0631",
    "\u0631\u0627\u062a\u0628",
    "\u0634\u0647\u0631\u064a\u0627",
    "\u062f\u0648\u0644\u0627\u0631",
)

#: The one fragment that makes the parser raise rather than answer. It
#: is kept out of `_hard_text` so that the ≥27-digit defect is reported
#: by the totality property alone instead of drowning every other
#: property in the same exception.
_OVERFLOW_FRAGMENT = "9" * 27

_hard_text = st.lists(st.sampled_from(_FRAGMENTS), min_size=1, max_size=6).map("".join)

_overflow_text = st.lists(
    st.sampled_from((*_FRAGMENTS, _OVERFLOW_FRAGMENT)),
    min_size=1,
    max_size=6,
).map("".join)

#: An amount small enough that quantizing to cents cannot overflow the
#: 28-digit Decimal context, so the properties below are about the
#: grammar rather than about the known `InvalidOperation` defect.
_amount = st.integers(min_value=0, max_value=10**12).map(Decimal)

_digits = st.text(alphabet=st.sampled_from("0123456789"), min_size=1, max_size=12)

_case_foldings: tuple[Callable[[str], str], ...] = (str.upper, str.lower, str.title)


def _indic_digits(text: str) -> str:
    """Rewrite ASCII digits as Arabic-Indic ones (U+0660..U+0669)."""
    return "".join(
        chr(_INDIC_ZERO + int(ch)) if ch in "0123456789" else ch for ch in text
    )


def _expected_currencies(text: str, default_currency: str | None) -> set[str]:
    """Every currency the text could possibly be talking about.

    Deliberately a superset: it is derived from the raw text without
    knowing which mention the parser picks, so "the resolved currency is
    one the text mentions (or the caller's default)" stays a statement
    about provenance rather than a restatement of the parser's own
    lookup order. A currency that appears only inside a stripped bonus
    clause is included here too, which is why the assertion cannot fail
    on a legitimate answer.
    """
    found: set[str] = set()
    upper = text.upper()
    for symbol, currency in _SYMBOLS:
        if symbol in text:
            found.add(currency)
    for code in _ISO_CODES:
        if code in upper:
            found.add(code)
    for alias, canonical in _ALIASES:
        if alias in upper:
            found.add(canonical)
    if default_currency is not None:
        found.add(default_currency)
    return found


def _figure(salary: object) -> tuple[object, object, object]:
    """The (min, max, currency) triple, ignoring the raw text.

    `raw_text` is by definition the text that was parsed, so two texts
    that state the same figure never compare equal as `ParsedSalary`.
    Every comparison below is about the figure.
    """
    return (salary.min, salary.max, salary.currency)  # type: ignore[attr-defined]


# --------------------------------------------------------------------------
# Rule: a parse is either an answer or a warning, never silence.
# --------------------------------------------------------------------------


def test_no_parse_is_silent() -> None:
    """`None` always carries a warning that says why.

    A `None` with no explanation is indistinguishable in a log from a
    parser that was never called, which is how an undisclosed salary
    turns into a bug nobody can find.
    """
    for text in ("", "   ", "competitive", "$", "k", "up to", "per hour"):
        result = parse_salary_detailed(text, default_currency="USD")
        if result.salary is None:
            assert result.warnings, f"a silent None for {text!r}"
        else:
            assert result.warnings == ()


@given(text=_hard_text)
@_GIVEN
def test_a_parse_is_either_an_answer_or_a_warning(text: str) -> None:
    """Rule: the outcome is total and explained, or it is a bug.

    Either a `ParsedSalary` obeying every invariant below, or `None`
    plus at least one warning. There is no third outcome, and never a
    half-built answer: no currency, no cadence, no bound at all.
    """
    result = parse_salary_detailed(text, default_currency="USD")
    if result.salary is None:
        assert result.warnings, f"a silent None for {text!r}"
        return
    salary = result.salary
    assert result.warnings == ()
    assert salary.currency is not None and salary.currency != ""
    assert validate_currency(salary.currency) == salary.currency
    assert isinstance(salary.period, SalaryPeriod)
    assert salary.min is not None or salary.max is not None
    assert salary.raw_text == text


# --------------------------------------------------------------------------
# Rule: a currency is never invented.
# --------------------------------------------------------------------------


@given(
    text=_hard_text,
    default_currency=st.one_of(st.none(), st.sampled_from(_ISO_CODES)),
)
@_GIVEN
def test_the_currency_is_never_invented(
    text: str, default_currency: str | None
) -> None:
    """Rule: the resolved currency is one the text mentions, or the default.

    A salary is attributed to a currency. If the parser can reach a
    currency that appears nowhere in the text and was not passed in, a
    posting priced in one currency is silently priced in another and
    every downstream conversion is off by that factor.
    """
    salary = parse_salary_text(text, default_currency=default_currency)
    if salary is None:
        return
    assert salary.currency in _expected_currencies(text, default_currency), (
        f"{text!r} (default {default_currency!r}) was priced as {salary.currency!r}"
    )


@given(
    amount=_amount,
    code=st.sampled_from(_ISO_CODES),
    case=st.sampled_from(_case_foldings),
)
@_GIVEN
def test_currency_code_case_never_changes_the_figure(
    amount: Decimal, code: str, case: Callable[[str], str]
) -> None:
    """Rule: the same currency in any case is the same currency.

    `EGP`, `egp` and `Egp` are one currency spelled three ways; neither
    the figure nor the canonical code may depend on which one a posting
    used.
    """
    canonical = parse_salary_text(f"{code} {amount}", default_currency=None)
    spelled = parse_salary_text(f"{case(code)} {amount}", default_currency=None)
    assert canonical is not None and spelled is not None
    assert canonical.currency == spelled.currency == code
    assert canonical.min == spelled.min == Money.of(amount, code)


@given(code=st.sampled_from(_ISO_CODES), amount=_amount)
@_GIVEN
def test_the_canonical_form_reparses_to_the_same_figure(
    code: str, amount: Decimal
) -> None:
    """Rule: a canonical spelling of a figure re-parses to that figure.

    The stable-under-re-spelling companion for salary, and the one that
    matters downstream: the normalised figure that goes into the
    `SalaryInfo` must print back in the canonical `$1,234.56` form and
    parse to the identical amount, or a re-import of the same posting
    computes a different number.
    """
    original = parse_salary_text(f"{code} {amount}", default_currency=None)
    assert original is not None and original.min is not None
    printed = f"{code} {original.min.amount:,}"
    reparsed = parse_salary_text(printed, default_currency=None)
    assert reparsed is not None
    assert reparsed.min == original.min
    assert reparsed.max == original.max
    assert reparsed.currency == original.currency


# --------------------------------------------------------------------------
# Rule: a range is ordered and never negative.
# --------------------------------------------------------------------------


@given(text=_hard_text)
@_GIVEN
def test_a_parsed_range_is_ordered(text: str) -> None:
    """Rule: `min <= max`, whichever order the posting wrote them in.

    "$120k - $90k" is the same range as "$90k - $120k", so the parser
    sorts. A range whose bounds were left reversed would let a floor
    filter reject a posting whose ceiling clears the floor.
    """
    salary = parse_salary_text(text, default_currency="USD")
    if salary is None or salary.min is None or salary.max is None:
        return
    assert salary.min.amount <= salary.max.amount
    assert salary.min.currency == salary.max.currency == salary.currency


@given(text=_hard_text)
@_GIVEN
def test_a_parsed_figure_is_never_negative(text: str) -> None:
    """Rule: no parse yields a negative salary.

    This grammar cannot state a negative number (`\\d+` carries no
    sign), so a negative bound would be a mis-parse - and a negative
    salary clears no floor while looking like a real figure.
    """
    salary = parse_salary_text(text, default_currency="USD")
    if salary is None:
        return
    for bound in (salary.min, salary.max, salary.bonus):
        if bound is not None:
            assert bound.amount >= 0


# --------------------------------------------------------------------------
# Rule: one number is one amount.
#
# The ASCII separators are the green control that proves the property
# is stated correctly; the Unicode ones are the strict xfails.
# --------------------------------------------------------------------------


@given(
    head=st.integers(min_value=1, max_value=999),
    group=st.integers(min_value=100, max_value=999),
    separator=st.sampled_from([",", "."]),
)
@_GIVEN
def test_ascii_grouping_separators_are_one_amount(
    head: int, group: int, separator: str
) -> None:
    """Rule (control): `1,234` and `1.234` are one amount of 1234.

    Three-digit groups behind a one-to-three-digit head are an
    unambiguous thousands separator in either spelling, and the parser
    says so instead of declining.
    """
    whole = f"{head}{group:03d}"
    spelled = f"{whole[:-3]}{separator}{whole[-3:]} USD"
    salary = parse_salary_text(spelled)
    assert salary is not None, f"{spelled!r} did not parse"
    assert salary.min == salary.max == Money.of(Decimal(whole), "USD")


@given(
    whole=st.integers(min_value=0, max_value=999),
    fraction=st.integers(min_value=0, max_value=99),
    separator=st.sampled_from([".", ","]),
)
@_GIVEN
def test_ascii_decimal_separators_are_one_amount(
    whole: int, fraction: int, separator: str
) -> None:
    """Rule (control): a two-digit tail is a decimal point.

    `12.34` and `12,34` are both 12.34 - two digits after the separator
    cannot be a thousands group, so the parser must scale rather than
    group.
    """
    spelled = f"{whole}{separator}{fraction:02d} USD"
    salary = parse_salary_text(spelled)
    assert salary is not None, f"{spelled!r} did not parse"
    assert (
        salary.min == salary.max == Money.of(Decimal(f"{whole}.{fraction:02d}"), "USD")
    )


@pytest.mark.xfail(
    strict=True,
    reason=(
        "DEFECT: U+066C/U+FF0C are not digit-grouping separators to the "
        "parser, so one number is read as two. Minimized example in "
        "test_an_arabic_thousands_separator_splits_one_number_into_two."
    ),
)
@given(
    head=st.integers(min_value=1, max_value=999),
    group=st.integers(min_value=100, max_value=999),
    separator=st.sampled_from([_ARABIC_THOUSANDS, _FULLWIDTH_COMMA]),
)
@_GIVEN_XFAIL
def test_unicode_grouping_separators_are_one_amount(
    head: int, group: int, separator: str
) -> None:
    """Rule: a non-ASCII thousands separator groups, it does not split."""
    whole = f"{head}{group:03d}"
    spelled = f"{whole[:-3]}{separator}{whole[-3:]} USD"
    salary = parse_salary_text(spelled)
    assert salary is not None, f"{spelled!r} did not parse"
    assert salary.min == salary.max == Money.of(Decimal(whole), "USD")


@pytest.mark.xfail(
    strict=True,
    reason=(
        "DEFECT: U+066B/U+FF0E are not decimal separators to the parser. "
        "Minimized example in "
        "test_an_arabic_decimal_separator_splits_one_number_into_two."
    ),
)
@given(
    whole=st.integers(min_value=0, max_value=999),
    fraction=st.integers(min_value=0, max_value=99),
    separator=st.sampled_from([_ARABIC_DECIMAL, _FULLWIDTH_STOP]),
)
@_GIVEN_XFAIL
def test_unicode_decimal_separators_are_one_amount(
    whole: int, fraction: int, separator: str
) -> None:
    """Rule: a non-ASCII decimal separator scales, it does not split."""
    spelled = f"{whole}{separator}{fraction:02d} USD"
    salary = parse_salary_text(spelled)
    assert salary is not None, f"{spelled!r} did not parse"
    assert (
        salary.min == salary.max == Money.of(Decimal(f"{whole}.{fraction:02d}"), "USD")
    )


@pytest.mark.xfail(strict=True, reason=DEFECT_SEPARATOR_REASON)
def test_an_arabic_thousands_separator_splits_one_number_into_two() -> None:
    """Minimized falsifying example for the grouping rule.

    50,000 written with Arabic-Indic digits and an Arabic thousands
    separator (U+066C) is 50,000. The parser cannot fold U+066C, so
    `_NUMBER_RE` stops at it and the posting is read as two amounts -
    "50" and "000" - producing a `0 - 50` range. A 50,000 posting then
    sits below every salary floor and is filtered out, which is the
    exact failure the module docstring exists to prevent. The
    Arabic-Indic digits themselves are fine; only the separator is not.
    """
    without_separator = "\u0665\u0660\u0660\u0660\u0660\u0660 USD"
    with_separator = "\u0665\u0660\u066c\u0660\u0660\u0660 USD"
    control = parse_salary_text(without_separator)
    assert control is not None
    assert control.min == control.max == Money.of(Decimal("50000"), "USD"), (
        "the Arabic-Indic digits must parse; only the separator is at fault"
    )

    salary = parse_salary_text(with_separator)
    assert salary is not None
    assert salary.min == salary.max == Money.of(Decimal("50000"), "USD"), (
        f"{with_separator!r} parsed as {salary.min} - {salary.max}"
    )


@pytest.mark.xfail(strict=True, reason=DEFECT_SEPARATOR_REASON)
def test_an_arabic_decimal_separator_splits_one_number_into_two() -> None:
    """Minimized falsifying example for the decimal rule.

    50.5 written with Arabic-Indic digits and an Arabic decimal separator
    (U+066B) is 50.5; the parser reads "50" and "5".
    """
    spelled = "\u0665\u0660\u066b\u0665 USD"
    salary = parse_salary_text(spelled)
    assert salary is not None
    assert salary.min == salary.max == Money.of(Decimal("50.5"), "USD"), (
        f"{spelled!r} parsed as {salary.min} - {salary.max}"
    )


# --------------------------------------------------------------------------
# Rule: the parser is a total function of its input.
#
# Known violation today - see the module docstring.
# --------------------------------------------------------------------------


@pytest.mark.xfail(
    strict=True,
    reason=(
        "DEFECT: `Decimal.quantize` raises InvalidOperation for an amount "
        "of 27+ integer digits (context precision 28), so the parse raises "
        "instead of answering None + a warning. Minimized example in "
        "test_an_amount_of_27_digits_raises_instead_of_answering."
    ),
)
@given(text=_overflow_text)
@_GIVEN_XFAIL
def test_parsing_never_raises(text: str) -> None:
    """Rule: parsing is total - garbage in, an answer or a warning out.

    `normalize_raw_job` is documented as "best-effort and total", and a
    source's `salary_raw` is untrusted third-party text. A parser that
    can raise takes down the whole normalisation of that posting.
    """
    result = parse_salary_detailed(text, default_currency="USD")
    assert result.salary is not None or result.warnings


@pytest.mark.xfail(strict=True, reason=DEFECT_OVERFLOW_REASON)
def test_an_amount_of_27_digits_raises_instead_of_answering() -> None:
    """Minimized falsifying example for totality.

    "$" + 27 nines has an integer part wider than the 28-digit Decimal
    context allows once two decimals are appended, so `Decimal.quantize`
    raises `InvalidOperation` inside `salary_parser._money` and it
    escapes `parse_salary_detailed` uncaught. The honest answer under
    the module's own rule is `None` plus a "malformed" warning.

    Traceback: `_parse` -> `_bounds` -> `_money` -> `Decimal.quantize` ->
    `decimal.InvalidOperation`.
    """
    spelled = "$" + "9" * 27
    result = parse_salary_detailed(spelled, default_currency="USD")
    assert result.salary is None
    assert result.warnings


def test_26_digits_is_the_largest_amount_the_parser_answers() -> None:
    """Pins the other side of the defect, so a fix knows what must keep working."""
    salary = parse_salary_text("$" + "9" * 26)
    assert salary is not None
    assert salary.min == Money.of(Decimal("9" * 26 + ".00"), "USD")


# --------------------------------------------------------------------------
# Rule: digits are read in the order they are printed.
#
# The documented RTL limitation, encoded rather than hidden.
# --------------------------------------------------------------------------


@given(digits=_digits)
@_GIVEN
def test_digits_are_read_left_to_right(digits: str) -> None:
    """Rule: the figure is the digit run in the order it was printed.

    No reordering and no grouping guess beyond what the grammar states -
    which is exactly why a visually reversed run yields the reversed
    figure (asserted in the next test) instead of a number the posting
    never stated.
    """
    salary = parse_salary_text(f"{digits} USD")
    assert salary is not None
    assert salary.min == salary.max == Money.of(Decimal(digits), "USD")


def test_a_visually_reversed_arabic_run_reads_back_reversed() -> None:
    """The documented limitation, pinned: the parser does not reorder RTL.

    An Egyptian posting whose PDF-extracted salary run came back in
    visual order parses to the reversed figure. `docs/architecture.md`
    records that as an extraction-layer limitation, so the parser
    reporting the digits it was handed is correct; pinning it here makes
    fixing it a deliberate decision rather than an accident.
    """
    reversed_run = "\u0660\u0660\u0660\u0660\u0665"  # visual order of "50000"
    salary = parse_salary_text(f"{reversed_run} USD")
    assert salary is not None
    assert salary.min == Money.of(Decimal("5"), "USD")


@given(amount=st.integers(min_value=0, max_value=10**9))
@_GIVEN
def test_arabic_indic_digits_equal_ascii_digits(amount: int) -> None:
    """Rule: two scripts, one number.

    Arabic-Indic digits are what an Egyptian posting prints, and
    `Decimal` accepts them, so the figure must be the figure the ASCII
    spelling produces. (The Arabic *separator* is the defect next door.)
    """
    ascii_text = f"{amount} USD"
    indic_text = f"{_indic_digits(str(amount))} USD"
    ascii_salary = parse_salary_text(ascii_text)
    indic_salary = parse_salary_text(indic_text)
    assert ascii_salary is not None and indic_salary is not None
    assert _figure(indic_salary) == _figure(ascii_salary)


# --------------------------------------------------------------------------
# Rule: bonus and equity never reach the comparable base.
# --------------------------------------------------------------------------


@given(
    base=st.integers(min_value=1, max_value=10**9),
    bonus=st.integers(min_value=1, max_value=10**9),
    prefix=st.sampled_from(["", "basic ", "\u0645\u0628\u0644\u0631 "]),
)
@_GIVEN
def test_a_bonus_never_enters_the_base(base: int, bonus: int, prefix: str) -> None:
    """Rule: "$A - $B per year + $C bonus" is a base of A..B and a bonus of C.

    The base is what a hard salary filter compares, so the bonus has to
    stay separable: if it leaked into the range, a posting that only
    clears the floor in bonus would pass the filter.
    """
    text = f"{prefix}${base:,} - ${base * 2:,} per year + ${bonus:,} bonus"
    salary = parse_salary_text(text)
    assert salary is not None, f"{text!r} did not parse"
    assert salary.min == Money.of(Decimal(base), "USD")
    assert salary.max == Money.of(Decimal(base * 2), "USD")
    assert salary.bonus == Money.of(Decimal(bonus), "USD")


@given(bonus=st.integers(min_value=1, max_value=10**9))
@_GIVEN
def test_a_bonus_with_no_base_is_unknown(bonus: int) -> None:
    """Rule: bonus-only disclosure resolves to nothing, not to the bonus."""
    assert parse_salary_text(f"+ ${bonus:,} bonus", default_currency="USD") is None


# --------------------------------------------------------------------------
# Rule: the ordinary posting grammar survives hard characters.
# --------------------------------------------------------------------------


@given(
    low=st.integers(min_value=1, max_value=10**9),
    high=st.integers(min_value=1, max_value=10**9),
    currency=st.sampled_from(_ISO_CODES),
    period_word=st.sampled_from(
        ["per year", "per annum", "a year", "annually", "yearly", "/ year"]
    ),
)
@_GIVEN
def test_a_plain_well_formed_posting_parses_exactly(
    low: int, high: int, currency: str, period_word: str
) -> None:
    """Rule: the ordinary case is exact - in either order, in any cadence word.

    The bound on a property suite: if this drifts, the parser is wrong
    about the postings it exists for and every hostile case above is
    noise.
    """
    # Both orderings must yield the same ordered range, whichever way the
    # posting wrote the two figures.
    expected_low, expected_high = min(low, high), max(low, high)
    for text in (
        f"{currency} {low:,} - {currency} {high:,} {period_word}",
        f"{currency} {high:,} - {currency} {low:,} {period_word}",
    ):
        salary = parse_salary_text(text)
        assert salary is not None, f"{text!r} did not parse"
        assert salary.min == Money.of(Decimal(expected_low), currency)
        assert salary.max == Money.of(Decimal(expected_high), currency)
        assert salary.currency == currency
        assert salary.period is SalaryPeriod.YEAR


@given(
    amount=st.integers(min_value=1, max_value=10**9),
    currency=st.sampled_from(_ISO_CODES),
    frame=st.sampled_from(["", "\u0645\u0628\u0644\u0631 ", "\u202e", "\u200f"]),
)
@_GIVEN
def test_an_rtl_frame_does_not_change_the_figure(
    amount: int, currency: str, frame: str
) -> None:
    """Rule: an Arabic or bidi frame around the figure changes nothing.

    The postings this product reads are Egyptian, so a bidi control or
    an Arabic lead-in must not move a digit, drop a currency or invent
    a cadence.
    """
    plain = parse_salary_text(f"{currency} {amount:,} per year")
    framed = parse_salary_text(f"{frame}{currency} {amount:,} per year")
    assert plain is not None and framed is not None
    assert _figure(framed) == _figure(plain)
    assert framed.period is plain.period is SalaryPeriod.YEAR


@given(
    currency=st.sampled_from(_ISO_CODES),
    conflicting=st.sampled_from(_ISO_CODES),
    amount=st.integers(min_value=1, max_value=10**9),
)
@_GIVEN
def test_two_currencies_are_never_silently_picked_between(
    currency: str, conflicting: str, amount: int
) -> None:
    """Rule: a currency conflict resolves to "unknown", never to one side.

    Picking either currency invents a conversion factor by omission.
    """
    assume(currency != conflicting)
    result = parse_salary_detailed(
        f"{currency} {amount:,} - {conflicting} {amount:,} per year"
    )
    assert result.salary is None
    assert result.warnings


_CADENCE_WORDS: dict[SalaryPeriod, str] = {
    SalaryPeriod.HOUR: "per hour",
    SalaryPeriod.DAY: "per day",
    SalaryPeriod.WEEK: "per week",
    SalaryPeriod.MONTH: "per month",
    SalaryPeriod.YEAR: "per year",
}


@given(
    first=st.sampled_from(sorted(_CADENCE_WORDS, key=lambda p: p.value)),
    second=st.sampled_from(sorted(_CADENCE_WORDS, key=lambda p: p.value)),
    low=st.integers(min_value=1, max_value=10**9),
    high=st.integers(min_value=1, max_value=10**9),
)
@_GIVEN
def test_two_cadences_are_never_silently_picked_between(
    first: SalaryPeriod, second: SalaryPeriod, low: int, high: int
) -> None:
    """Rule: a cadence conflict resolves to "unknown", never to one side.

    Picking one cadence invents a factor of 12, 52, 260 or 2080.
    """
    assume(first is not second)
    text = (
        f"USD {low:,} {_CADENCE_WORDS[first]} and USD {high:,} {_CADENCE_WORDS[second]}"
    )
    result = parse_salary_detailed(text)
    assert result.salary is None
    assert result.warnings


@given(
    amount=st.integers(min_value=1, max_value=10**9),
    percent=st.integers(min_value=1, max_value=99),
)
@_GIVEN
def test_a_percentage_is_never_mistaken_for_a_salary(amount: int, percent: int) -> None:
    """Rule: a ratio is not an amount, and it does not taint the base.

    "10%" on its own discloses nothing. "10% of 100,000" discloses 100,000
    - the base, not the percentage - so the figure is exactly the base.
    """
    assert parse_salary_text(f"{percent}%", default_currency="USD") is None
    salary = parse_salary_text(f"{percent}% of {amount:,}", default_currency="USD")
    assert salary is not None
    assert salary.min == salary.max == Money.of(Decimal(amount), "USD")


@given(years=st.integers(min_value=1, max_value=40))
@_GIVEN
def test_a_tenure_is_never_mistaken_for_a_salary(years: int) -> None:
    """Rule: "5 years" is experience, not pay - same for days, months, hours."""
    for text in (f"{years} years", f"{years} days", f"{years} hrs", f"{years} months"):
        assert parse_salary_text(text, default_currency="USD") is None, text


@given(amount=st.integers(min_value=1, max_value=10**9))
@_GIVEN
def test_total_compensation_is_never_reported_as_a_base(amount: int) -> None:
    """Rule: a total-comp figure is not a comparable base salary.

    Comparing a total that includes bonus and equity against a base
    floor admits postings that pay below the floor in base pay.
    """
    assert parse_salary_text(f"total comp ${amount:,}", default_currency="USD") is None


@given(
    amount=st.integers(min_value=1, max_value=10**9),
    cadence=st.sampled_from(
        ["bi-weekly", "biweekly", "semi-monthly", "semimonthly", "bi monthly"]
    ),
)
@_GIVEN
def test_an_ambiguous_cadence_is_never_projected(amount: int, cadence: str) -> None:
    """Rule: bi-weekly and semi-monthly have no defensible projection.

    A fortnight is 26 or 27 periods a year and a semi-month is 24 or 26;
    annualising either would invent the very factor the candidate's
    floor depends on.
    """
    assert (
        parse_salary_text(f"USD {amount:,} {cadence}", default_currency="USD") is None
    )
