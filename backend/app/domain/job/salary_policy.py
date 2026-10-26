"""Salary policy evaluation (spec §8).

The policy answers one question — does a posting's salary satisfy
the candidate's floors — with one of five explicit verdicts. The
hard rule from the money module applies throughout: a figure that
cannot be resolved is surfaced, never guessed. A missing FX rate
yields `SALARY_UNKNOWN`; a rate older than the freshness window
yields `STALE`; neither is silently converted.

Every cadence is projected onto a year before comparison, so an
hourly, daily, monthly and annual posting are compared on one
axis. A floor stated in another cadence is projected the same
way, so `("EGP", "MONTH"): 25000` and `("EGP", "YEAR"): 300000`
are the same floor.

When several floors are configured, the worst per-floor outcome
wins: a single `REJECT` rejects the posting, a single `STALE`
flags the whole verdict, and a `REVIEW` range outranks a missing
rate because it is actionable data rather than absent data.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Final

from app.domain.common.clock import Clock
from app.domain.common.money import Money, SalaryPeriod
from app.domain.job.salary import MoneyRange, PeriodAssumptions, SalaryInfo
from app.domain.ports import FXRate, FXRateProvider

#: How old an FX rate may be before a conversion built on it is
#: flagged `STALE` rather than trusted.
DEFAULT_MAX_RATE_AGE_DAYS: Final[float] = 7.0


class SalaryOutcome(StrEnum):
    """The five verdicts the policy can reach."""

    REJECT = "REJECT"
    REVIEW = "REVIEW"
    ELIGIBLE = "ELIGIBLE"
    SALARY_UNKNOWN = "SALARY_UNKNOWN"
    STALE = "STALE"


@dataclass(frozen=True, slots=True)
class FloorResult:
    """The per-floor comparison, for audit and the UI."""

    currency: str
    period: str
    outcome: SalaryOutcome
    reason: str


@dataclass(frozen=True, slots=True)
class SalaryVerdict:
    """The policy's answer for one posting.

    `passes` is the only question the pipeline asks: a `REJECT`
    (below a floor, or an undisclosed salary under a
    disclosure requirement) is the sole non-passing outcome.
    `REVIEW`, `SALARY_UNKNOWN` and `STALE` all pass — they are
    surfaced to the user, not silently dropped.
    """

    outcome: SalaryOutcome
    reasons: tuple[str, ...] = ()
    floors: tuple[FloorResult, ...] = ()

    @property
    def passes(self) -> bool:
        return self.outcome is not SalaryOutcome.REJECT


#: Aggregation order: the worst per-floor outcome wins.
_SEVERITY: Final[dict[SalaryOutcome, int]] = {
    SalaryOutcome.REJECT: 4,
    SalaryOutcome.STALE: 3,
    SalaryOutcome.REVIEW: 2,
    SalaryOutcome.SALARY_UNKNOWN: 1,
    SalaryOutcome.ELIGIBLE: 0,
}


async def evaluate(
    job_salary: SalaryInfo | None,
    salary_floors: Mapping[tuple[str, str], int | Decimal],
    require_disclosed_salary: bool,
    fx_provider: FXRateProvider,
    *,
    clock: Clock,
    max_rate_age_days: float = DEFAULT_MAX_RATE_AGE_DAYS,
) -> SalaryVerdict:
    """Evaluate one posting's salary against the candidate's floors.

    `job_salary` is the posting's parsed salary (`None` or an
    unknown `SalaryInfo` when the posting discloses nothing).
    `salary_floors` maps ``(ISO-4217 currency, SalaryPeriod)`` to
    the minimum acceptable amount in that cadence. The clock is
    injected so rate staleness is reproducible; no rate is ever
    invented here.

    The cadence axis is not a parameter: it is read from the posting
    itself, so the posting and its floors are always projected with
    one `PeriodAssumptions` (spec §3.5.2).
    """
    if job_salary is None or not job_salary.is_known:
        if require_disclosed_salary:
            return SalaryVerdict(
                SalaryOutcome.REJECT,
                ("salary_not_disclosed",),
            )
        return SalaryVerdict(
            SalaryOutcome.SALARY_UNKNOWN,
            ("salary_not_disclosed",),
        )

    # Compare original evidence at full precision. Rounded display projections
    # must never move a salary across the candidate's minimum.
    if job_salary.original.period is SalaryPeriod.UNKNOWN:
        return SalaryVerdict(SalaryOutcome.SALARY_UNKNOWN, ("unknown_period",))
    multiplier = job_salary.assumptions.annual_multiplier(job_salary.original.period)
    original = job_salary.original
    annual = (
        MoneyRange(
            min=Money(original.min.amount * multiplier, original.min.currency)
            if original.min
            else None,
            max=Money(original.max.amount * multiplier, original.max.currency)
            if original.max
            else None,
        )
        if original.min or original.max
        else None
    )
    job_currency = job_salary.original.currency
    if annual is None or job_currency is None:
        return SalaryVerdict(
            SalaryOutcome.SALARY_UNKNOWN,
            ("salary_not_normalized",),
        )
    if not salary_floors:
        return SalaryVerdict(SalaryOutcome.ELIGIBLE)

    # One axis for both sides: the floor is annualized with the same
    # schedule the posting was annualized with. Callers cannot pass a
    # different one, so the two sides cannot disagree.
    assumptions = job_salary.assumptions
    rates: dict[tuple[str, str], FXRate | None] = {}
    results: list[FloorResult] = []
    for (currency, period), floor in salary_floors.items():
        results.append(
            await _evaluate_floor(
                annual=annual,
                job_currency=job_currency,
                floor_currency=currency,
                period=period,
                floor=floor,
                fx_provider=fx_provider,
                clock=clock,
                max_rate_age_days=max_rate_age_days,
                assumptions=assumptions,
                rates=rates,
            )
        )

    overall = max(
        (result.outcome for result in results),
        key=lambda outcome: _SEVERITY[outcome],
    )
    reasons = tuple(
        result.reason for result in results if result.outcome is not SalaryOutcome.ELIGIBLE
    )
    return SalaryVerdict(overall, reasons, tuple(results))


async def _evaluate_floor(  # noqa: PLR0911 — explicit fail-closed floor outcomes
    *,
    annual: MoneyRange,
    job_currency: str,
    floor_currency: str,
    period: str,
    floor: int | Decimal,
    fx_provider: FXRateProvider,
    clock: Clock,
    max_rate_age_days: float,
    assumptions: PeriodAssumptions,
    rates: dict[tuple[str, str], FXRate | None],
) -> FloorResult:
    """One floor, one verdict. Never raises on an unknown cadence."""
    try:
        cadence = SalaryPeriod(period)
    except ValueError:
        return FloorResult(floor_currency, period, SalaryOutcome.SALARY_UNKNOWN, "unknown_period")

    floor_annual = Decimal(floor) * assumptions.annual_multiplier(cadence)

    if job_currency == floor_currency:
        converted = annual
    else:
        rate = await _cached_rate(job_currency, floor_currency, fx_provider, rates)
        if rate is None:
            return FloorResult(
                floor_currency,
                period,
                SalaryOutcome.SALARY_UNKNOWN,
                "fx_rate_unavailable",
            )
        age = clock.now() - rate.rate_timestamp
        if age > timedelta(days=max_rate_age_days):
            return FloorResult(
                floor_currency,
                period,
                SalaryOutcome.STALE,
                "fx_rate_stale",
            )
        if not rate.rate.is_finite() or rate.rate <= 0:
            return FloorResult(
                floor_currency, period, SalaryOutcome.SALARY_UNKNOWN, "fx_rate_invalid"
            )
        converted = MoneyRange(
            min=Money(annual.min.amount * rate.rate, floor_currency) if annual.min else None,
            max=Money(annual.max.amount * rate.rate, floor_currency) if annual.max else None,
        )

    if converted.max is not None and converted.max.amount < floor_annual:
        return FloorResult(floor_currency, period, SalaryOutcome.REJECT, "below_minimum")
    if converted.min is not None and converted.min.amount >= floor_annual:
        return FloorResult(floor_currency, period, SalaryOutcome.ELIGIBLE, "meets_minimum")
    return FloorResult(floor_currency, period, SalaryOutcome.REVIEW, "range_overlaps_floor")


async def _cached_rate(
    job_currency: str,
    floor_currency: str,
    fx_provider: FXRateProvider,
    rates: dict[tuple[str, str], FXRate | None],
) -> FXRate | None:
    """One `get_rate` call per currency pair, per evaluation.

    Several floors in one currency are compared against the same
    market, so they read one rate - and one `rate_timestamp`, so they
    agree about whether that rate is stale instead of each deciding
    separately.
    """
    pair = (job_currency, floor_currency)
    if pair not in rates:
        rates[pair] = await fx_provider.get_rate(job_currency, floor_currency)
    return rates[pair]


__all__ = [
    "DEFAULT_MAX_RATE_AGE_DAYS",
    "FloorResult",
    "SalaryOutcome",
    "SalaryVerdict",
    "evaluate",
]
