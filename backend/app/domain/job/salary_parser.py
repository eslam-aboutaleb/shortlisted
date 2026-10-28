"""Free-text salary parsing (spec §3.5.3).

The parser is deliberately conservative: it returns a figure only when
the text states one unambiguously. Ambiguous and malformed input
yields `None` plus a warning, never a guessed number, because a wrong
figure silently defeats the salary floor filter. Bonus and equity are
stripped from the comparable base and recorded separately (spec §3.5.4).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Final

from app.domain.common.money import Money, SalaryPeriod

_CURRENCY_SYMBOLS: Final[dict[str, str]] = {
    "$": "USD",
    "€": "EUR",
    "£": "GBP",
    "¥": "JPY",
    "₹": "INR",
    "₩": "KRW",
    "₽": "RUB",
    "₺": "TRY",
    "₦": "NGN",
    "₫": "VND",
    "₴": "UAH",
    "₪": "ILS",
    "฿": "THB",
    "₱": "PHP",
}

PREFIXED_SYMBOLS: Final[tuple[tuple[str, str], ...]] = (
    ("US$", "USD"),
    ("CA$", "CAD"),
    ("A$", "AUD"),
    ("NZ$", "NZD"),
    ("HK$", "HKD"),
    ("SG$", "SGD"),
    ("CN¥", "CNY"),
)

_CODE_ALIASES: Final[dict[str, str]] = {"RMB": "CNY"}

SUPPORTED_CURRENCIES: Final[frozenset[str]] = frozenset(
    {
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
    }
)

_ALL_CURRENCIES: Final[frozenset[str]] = SUPPORTED_CURRENCIES | frozenset(_CODE_ALIASES)

_NUMBER_RE: Final[re.Pattern[str]] = re.compile(r"\d+(?:[.,]\d+)*")

_SCALE_RE: Final[re.Pattern[str]] = re.compile(r"\s*([kKmM])(?![a-zA-Z])")

_LAKH_RE: Final[re.Pattern[str]] = re.compile(r"\s*(?:lpa|lakhs?|crores?|crs?)\b", re.I)

_BONUS_EQUITY_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:bonus(?:es)?|equity|stock\s+options?|rsus?|shares?)\b",
    re.I,
)

_CLAUSE_BOUNDARY_RE: Final[re.Pattern[str]] = re.compile(
    r"\+|\(|\b(?:plus|and|with|including)\b",
    re.I,
)

_TOTAL_COMP_RE: Final[re.Pattern[str]] = re.compile(r"\btotal\s+(?:comp|compensation)\b", re.I)

_AMBIGUOUS_CADENCE_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:bi[\s-]?weekly|semi[\s-]?monthly|bi[\s-]?monthly)\b",
    re.I,
)

_UP_TO_RE: Final[re.Pattern[str]] = re.compile(r"\bup\s+to\b", re.I)

_MIN_ONLY_BEFORE_RE: Final[re.Pattern[str]] = re.compile(r"\b(?:at\s+least|from)\b", re.I)

_OR_MORE_RE: Final[re.Pattern[str]] = re.compile(r"\bor\s+more\b", re.I)

_PERCENT_RE: Final[re.Pattern[str]] = re.compile(r"\s*%")

_BARE_TIME_NOUN_RE: Final[re.Pattern[str]] = re.compile(
    r"\s*(?:years?|yrs?|months?|mos?|weeks?|wks?|days?|hours?|hrs?)\b",
    re.I,
)

_PERIOD_CUES: Final[tuple[tuple[SalaryPeriod, re.Pattern[str]], ...]] = (
    (
        SalaryPeriod.HOUR,
        re.compile(
            r"\bhourly\b|\bper\s*hours?\b|\bper\s*hrs?\b|/\s*hours?\b|/\s*hrs?\b",
            re.I,
        ),
    ),
    (
        SalaryPeriod.DAY,
        re.compile(r"\bdaily\b|\bper\s*days?\b|/\s*days?\b", re.I),
    ),
    (
        SalaryPeriod.WEEK,
        re.compile(
            r"\bweekly\b|\bper\s*weeks?\b|\bper\s*wks?\b|/\s*weeks?\b|/\s*wks?\b",
            re.I,
        ),
    ),
    (
        SalaryPeriod.MONTH,
        re.compile(
            r"\bmonthly\b|\bper\s*months?\b|\bper\s*mos?\b|/\s*months?\b|/\s*mos?\b",
            re.I,
        ),
    ),
    (
        SalaryPeriod.YEAR,
        re.compile(
            r"\bannum\b|\bannual(?:ly)?\b|\byearly\b|\bper\s*years?\b|\bper\s*yrs?\b"
            r"|/\s*years?\b|/\s*yrs?\b|\ba\s+year\b",
            re.I,
        ),
    ),
)

_LPA_PERIOD_CUE: Final[re.Pattern[str]] = re.compile(r"\b(?:lpa|lakhs?)\b", re.I)

_ISO_CODE_RE: Final[re.Pattern[str]] = re.compile(r"\b([A-Z]{3})\b", re.I)

_ADJACENCY_WINDOW: Final[int] = 16

_CENTS: Final[Decimal] = Decimal("0.01")


class _AmountKind(StrEnum):
    BOTH = "both"
    MIN_ONLY = "min_only"
    MAX_ONLY = "max_only"


@dataclass(frozen=True, slots=True)
class ParsedSalary:
    """A salary figure parsed from free text, with bonus/equity split out."""

    min: Money | None
    max: Money | None
    currency: str | None
    period: SalaryPeriod
    raw_text: str
    bonus: Money | None = None
    bonus_raw: str | None = None
    equity_raw: str | None = None


@dataclass(frozen=True, slots=True)
class SalaryParseResult:
    """The parse outcome: the salary, or `None` plus why."""

    salary: ParsedSalary | None
    warnings: tuple[str, ...] = ()


def parse_salary_text(
    text: str,
    *,
    default_currency: str | None = None,
    default_period: SalaryPeriod = SalaryPeriod.YEAR,
) -> ParsedSalary | None:
    """Parse a salary string, or `None` when it is ambiguous or malformed."""
    return parse_salary_detailed(
        text, default_currency=default_currency, default_period=default_period
    ).salary


def parse_salary_detailed(
    text: str,
    *,
    default_currency: str | None = None,
    default_period: SalaryPeriod = SalaryPeriod.YEAR,
) -> SalaryParseResult:
    """Parse a salary string, keeping the warnings that explain a `None`."""
    salary, problem = _parse(text, default_currency, default_period)
    if problem is not None:
        return SalaryParseResult(None, (problem,))
    if salary is None:
        return SalaryParseResult(None, (f"no salary amount found in {text!r}",))
    return SalaryParseResult(salary)


@dataclass(frozen=True, slots=True)
class _Amount:
    value: Decimal
    start: int
    end: int
    currency: str | None
    period: SalaryPeriod | None
    #: The scale/lakh/crore suffix this figure carried itself, or `None`
    #: when it carried none. Kept apart from `value` so a suffix shared
    #: by a range ("$60-70k") can be bound to every bound without
    #: re-deriving it from the text.
    multiplier: Decimal | None = None


def _parse(
    text: str,
    default_currency: str | None,
    default_period: SalaryPeriod,
) -> tuple[ParsedSalary | None, str | None]:
    problem = _text_problem(text)
    if problem is not None:
        return None, problem
    working, clauses = _strip_bonus_equity(text)
    amounts = _find_amounts(working, default_currency)
    problem = _amounts_problem(text, amounts)
    if problem is not None:
        return None, problem
    currency = _resolve_currency(amounts, working)
    period = _resolve_period(working, amounts, default_period)
    # These checks narrow `currency` to a non-empty `str` and
    # `period` to a `SalaryPeriod` for the type checker: a
    # `None` here is a parse failure, not a guessable default.
    if currency is None or currency == "":
        return None, (
            f"no currency in {text!r}"
            if currency is None
            else f"conflicting currencies in {text!r}"
        )
    if period is None:
        return None, f"conflicting pay periods in {text!r}"
    kind = _range_kind(text, amounts)
    low, high = _bounds(_bind_shared_suffix(amounts), kind, currency)
    bonus, bonus_raw = _bonus_from_clauses(clauses, currency)
    equity_raw = _equity_from_clauses(clauses)
    if low is None and high is None:
        return None, f"only bonus or equity disclosed in {text!r}"
    salary = ParsedSalary(
        min=low,
        max=high,
        currency=currency,
        period=period,
        raw_text=text,
        bonus=bonus,
        bonus_raw=bonus_raw,
        equity_raw=equity_raw,
    )
    return salary, None


def _text_problem(text: str) -> str | None:
    if not text.strip():
        return "empty salary text"
    if _TOTAL_COMP_RE.search(text):
        return "total compensation is not a comparable base salary"
    if _AMBIGUOUS_CADENCE_RE.search(text):
        return "ambiguous pay cadence (bi-weekly/semi-monthly)"
    return None


def _amounts_problem(text: str, amounts: list[_Amount]) -> str | None:
    if not amounts:
        return f"no salary amount found in {text!r}"
    if len(amounts) > 2:
        return f"too many salary amounts in {text!r}"
    return None


def _strip_bonus_equity(text: str) -> tuple[str, list[str]]:
    """Remove bonus/equity clauses, returning the base text and the clauses."""
    clauses: list[str] = []
    working = text
    while True:
        match = _BONUS_EQUITY_RE.search(working)
        if match is None:
            return working, clauses
        start = _clause_start(working, match.start())
        end = _clause_end(working, match.end())
        clauses.append(_clean_clause(working[start:end]))
        working = working[:start] + " " + working[end:]


def _clause_start(text: str, position: int) -> int:
    start = 0
    for match in _CLAUSE_BOUNDARY_RE.finditer(text, 0, position):
        start = match.end()
    return start


def _clause_end(text: str, position: int) -> int:
    for index in range(position, len(text)):
        if text[index] in "(),+":
            return index
    return len(text)


def _clean_clause(clause: str) -> str:
    cleaned = clause.strip().strip("()+,").strip()
    return re.sub(r"^(?:with|including|and)\s+", "", cleaned, flags=re.I).strip()


def _find_amounts(text: str, default_currency: str | None) -> list[_Amount]:
    """Every number in `text` that is a salary amount, with its context."""
    amounts: list[_Amount] = []
    for match in _NUMBER_RE.finditer(text):
        amount = _build_amount(text, match, default_currency)
        if amount is not None:
            amounts.append(amount)
    return amounts


def _build_amount(text: str, match: re.Match[str], default_currency: str | None) -> _Amount | None:
    number = match.group(0)
    end = match.end()
    scale_match = _SCALE_RE.match(text, end)
    lakh_match = _LAKH_RE.match(text, end)
    token_end = end
    multiplier: Decimal | None = None
    period: SalaryPeriod | None = None
    if lakh_match:
        multiplier = _lakh_multiplier(lakh_match.group(0))
        token_end = lakh_match.end()
        period = SalaryPeriod.YEAR
    elif scale_match:
        multiplier = _scale_multiplier(scale_match.group(1))
        token_end = scale_match.end()
    if _PERCENT_RE.match(text, end):
        return None
    if period is None and _BARE_TIME_NOUN_RE.match(text, end):
        return None
    value = _parse_number(number, has_scale=token_end != end)
    if value is None:
        return None
    currency = _adjacent_currency(text, match.start(), token_end)
    if currency is None:
        currency = default_currency
    amount_period = period or _period_after(text, token_end)
    if token_end == end and currency is None and amount_period is None and default_currency is None:
        return None
    return _Amount(
        value=value if multiplier is None else value * multiplier,
        start=match.start(),
        end=token_end,
        currency=currency,
        period=amount_period,
        multiplier=multiplier,
    )


def _lakh_multiplier(text: str) -> Decimal:
    if "cr" in text.lower():
        return Decimal("10000000")
    return Decimal("100000")


def _scale_multiplier(scale: str) -> Decimal:
    if scale.lower() == "k":
        return Decimal("1000")
    return Decimal("1000000")


def _parse_number(raw: str, *, has_scale: bool) -> Decimal | None:
    """Parse a number that may use "," or "." as grouping or decimal mark.

    With a scale suffix ("1.234M") the separator is a decimal point;
    without one, three-digit groups are thousands separators, so
    "1.234" is 1234 and "1.23" is 1.23.
    """
    text = raw.strip()
    has_comma = "," in text
    has_dot = "." in text
    if has_comma and has_dot:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif has_comma:
        text = _fold_separator(text, ",")
    elif has_dot and not has_scale:
        text = _fold_separator(text, ".")
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def _fold_separator(text: str, separator: str) -> str:
    parts = text.split(separator)
    if len(parts) > 1 and all(len(part) == 3 for part in parts[1:]) and len(parts[0]) <= 3:
        return text.replace(separator, "")
    if len(parts) == 2 and len(parts[1]) != 3:
        return text.replace(separator, ".")
    return text


def _adjacent_currency(text: str, start: int, end: int) -> str | None:
    """The currency symbol or ISO code nearest to the amount, if any."""
    before = text[max(0, start - _ADJACENCY_WINDOW) : start]
    after = text[end : end + _ADJACENCY_WINDOW]
    currency = _nearest_currency_before(before)
    if currency is not None:
        return currency
    return _nearest_currency_after(after)


def _nearest_currency_before(before: str) -> str | None:
    mentions = _currency_mentions(before)
    if not mentions:
        return None
    mentions.sort(key=lambda mention: (mention[1], mention[1] - mention[0]))
    return mentions[-1][2]


def _nearest_currency_after(after: str) -> str | None:
    mentions = _currency_mentions(after)
    if not mentions:
        return None
    mentions.sort()
    return mentions[0][2]


def _currency_mentions(text: str) -> list[tuple[int, int, str]]:
    mentions: list[tuple[int, int, str]] = []
    for symbol, currency in PREFIXED_SYMBOLS:
        position = text.rfind(symbol)
        if position >= 0:
            mentions.append((position, position + len(symbol), currency))
    for symbol, currency in _CURRENCY_SYMBOLS.items():
        position = text.rfind(symbol)
        if position >= 0:
            mentions.append((position, position + 1, currency))
    position = text.upper().rfind("RMB")
    if position >= 0:
        mentions.append((position, position + 3, "CNY"))
    for match in _ISO_CODE_RE.finditer(text):
        code = match.group(1).upper()
        if code in _ALL_CURRENCIES:
            mentions.append((match.start(), match.end(), _CODE_ALIASES.get(code, code)))
    return mentions


def _period_after(text: str, end: int) -> SalaryPeriod | None:
    """The pay-period cue immediately following an amount, if any."""
    window = text[end : end + _ADJACENCY_WINDOW]
    for period, pattern in _PERIOD_CUES:
        if pattern.search(window):
            return period
    if _LPA_PERIOD_CUE.search(window):
        return SalaryPeriod.YEAR
    return None


def _resolve_currency(amounts: list[_Amount], text: str) -> str | None:
    """One currency for every amount, or `""` when they conflict."""
    currencies = {amount.currency for amount in amounts if amount.currency}
    if len(currencies) > 1:
        return ""
    if currencies:
        return next(iter(currencies))
    mentioned = _mentioned_currencies(text)
    if len(mentioned) == 1:
        return next(iter(mentioned))
    if len(mentioned) > 1:
        return ""
    return None


def _mentioned_currencies(text: str) -> set[str]:
    found: set[str] = set()
    for symbol, currency in PREFIXED_SYMBOLS:
        if symbol in text:
            found.add(currency)
    for symbol, currency in _CURRENCY_SYMBOLS.items():
        if symbol in text:
            found.add(currency)
    if "RMB" in text.upper():
        found.add("CNY")
    for match in _ISO_CODE_RE.finditer(text):
        code = match.group(1).upper()
        if code in _ALL_CURRENCIES:
            found.add(_CODE_ALIASES.get(code, code))
    return found


def _resolve_period(
    text: str, amounts: list[_Amount], default: SalaryPeriod
) -> SalaryPeriod | None:
    """One pay period for the whole figure, or `None` when they conflict."""
    periods = {amount.period for amount in amounts if amount.period}
    for period, pattern in _PERIOD_CUES:
        if pattern.search(text):
            periods.add(period)
    if _LPA_PERIOD_CUE.search(text):
        periods.add(SalaryPeriod.YEAR)
    if len(periods) > 1:
        return None
    if periods:
        return next(iter(periods))
    return default


def _range_kind(text: str, amounts: list[_Amount]) -> _AmountKind:
    """Whether the figure is a point, a floor or a ceiling.

    A floor marker ("from", "at least", "or more", a trailing "+")
    only describes a floor when it governs a single figure. With two
    figures the ceiling is stated as well, so "from $60k to $70k" is a
    range: collapsing it to a floor would drop a figure the posting
    disclosed.
    """
    first = amounts[0]
    last = amounts[-1]
    before = text[max(0, first.start - _ADJACENCY_WINDOW) : first.start]
    after = text[last.end : last.end + _ADJACENCY_WINDOW]
    if _UP_TO_RE.search(before):
        return _AmountKind.MAX_ONLY
    if len(amounts) == 1 and (
        _MIN_ONLY_BEFORE_RE.search(before) or after.startswith("+") or _OR_MORE_RE.search(after)
    ):
        return _AmountKind.MIN_ONLY
    return _AmountKind.BOTH


def _bind_shared_suffix(amounts: list[_Amount]) -> list[_Amount]:
    """Give a shared trailing scale suffix to every bound that lacks one.

    "$60-70k" and "₹12-15 lakh" write the scale once and let it cover
    the whole range, exactly as the currency symbol does. Binding it to
    the figure it sits behind leaves the earlier bound at its bare
    number - 60 against 70,000 - so the recorded floor is off by the
    scale factor. That is a miscalibration, not a guess, and it is
    worse than one: it looks like a figure and it sorts as one.

    A figure carrying its own suffix is never re-scaled, so
    "$60k-70k" and "$60k to $70k" parse exactly as they always did,
    and a single figure is untouched. The cadence a lakh/crore suffix
    implies is inherited alongside the scale.
    """
    if len(amounts) < 2:
        return amounts
    shared = amounts[-1].multiplier
    if shared is None or shared == 1:
        return amounts
    bound: list[_Amount] = []
    for amount in amounts:
        if amount.multiplier is not None:
            bound.append(amount)
            continue
        bound.append(
            _Amount(
                value=amount.value * shared,
                start=amount.start,
                end=amount.end,
                currency=amount.currency,
                period=amount.period if amount.period is not None else amounts[-1].period,
                multiplier=shared,
            )
        )
    return bound


def _bounds(
    amounts: list[_Amount], kind: _AmountKind, currency: str
) -> tuple[Money | None, Money | None]:
    values = sorted(amount.value for amount in amounts)
    low = _money(values[0], currency)
    high = _money(values[-1], currency)
    if kind is _AmountKind.MAX_ONLY:
        return None, high
    if kind is _AmountKind.MIN_ONLY:
        return low, None
    return low, high


def _money(value: Decimal, currency: str) -> Money:
    return Money.of(value.quantize(_CENTS), currency)


def _bonus_from_clauses(clauses: list[str], currency: str) -> tuple[Money | None, str | None]:
    """The bonus amount, if a clause states one, plus the raw clauses."""
    bonus_clauses = [clause for clause in clauses if re.search(r"\bbonus(?:es)?\b", clause, re.I)]
    if not bonus_clauses:
        return None, None
    raw = " ".join(bonus_clauses)
    for clause in bonus_clauses:
        amounts = _find_amounts(clause, currency)
        if len(amounts) == 1:
            return _money(amounts[0].value, currency), raw
    return None, raw


def _equity_from_clauses(clauses: list[str]) -> str | None:
    equity_clauses = [
        clause
        for clause in clauses
        if re.search(r"\b(?:equity|stock\s+options?|rsus?|shares?)\b", clause, re.I)
    ]
    if not equity_clauses:
        return None
    return " ".join(equity_clauses)


__all__ = [
    "ParsedSalary",
    "SalaryParseResult",
    "parse_salary_detailed",
    "parse_salary_text",
]
