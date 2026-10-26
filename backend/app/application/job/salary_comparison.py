"""Explicit pay comparisons using the existing salary policy and injected FX.

JobSpy's compensation model is a reference for preserving original currency,
interval and bounds; no upstream code is copied.
"""

from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Literal

from app.domain.common.clock import Clock
from app.domain.common.errors import PermanentError
from app.domain.common.money import SalaryPeriod
from app.domain.common.text_norm import stable_hash
from app.domain.job.salary import SalaryInfo
from app.domain.job.salary_parser import SUPPORTED_CURRENCIES
from app.domain.job.salary_policy import SalaryOutcome, evaluate
from app.domain.ports import FXRate, FXRateProvider

UnknownHandling = Literal["INCLUDE_WITH_LABEL", "EXCLUDE", "REVIEW"]


@dataclass(frozen=True)
class SalaryComparisonPolicy:
    amount: Decimal
    currency: str
    period: SalaryPeriod
    minimum_or_preferred: Literal["MINIMUM", "PREFERRED"] = "MINIMUM"
    unknown_handling: UnknownHandling = "INCLUDE_WITH_LABEL"
    fx_version: str = "latest"
    tax_basis: str = "UNKNOWN"
    assumptions_version: str = "recorded-work-schedule-v1"

    def __post_init__(self) -> None:
        if not self.amount.is_finite() or not 0 <= self.amount <= Decimal("1000000000000"):
            raise PermanentError("Salary amount must be finite and between 0 and 1 trillion.")
        if self.currency not in SUPPORTED_CURRENCIES or self.period is SalaryPeriod.UNKNOWN:
            raise PermanentError("Choose a supported salary currency and pay period.")


@dataclass(frozen=True)
class SalaryComparison:
    classification: str
    reason: str
    accepted: bool
    fx_rate: FXRate | None = None
    assumptions_version: str = "recorded-work-schedule-v1"
    work_schedule: dict[str, int] | None = None


class CachedFX:
    """One observed quote per pair per request; no invented or silent stale rates."""

    name = "comparison-cache"
    requires_credentials = False

    def __init__(self, provider: FXRateProvider | None) -> None:
        self.provider = provider
        self.rates: dict[tuple[str, str], FXRate | None] = {}

    async def is_configured(self) -> bool:
        return self.provider is not None

    async def supports(self, base: str, quote: str) -> bool:
        return await self.get_rate(base, quote) is not None

    async def get_rate(self, base: str, quote: str) -> FXRate | None:
        pair = (base, quote)
        if pair not in self.rates:
            try:
                self.rates[pair] = (
                    await self.provider.get_rate(base, quote) if self.provider else None
                )
            except Exception:
                self.rates[pair] = None
        return self.rates[pair]


async def compare_salary(  # noqa: PLR0911 — explicit fail-closed comparison outcomes
    salary: SalaryInfo | None,
    policy: SalaryComparisonPolicy,
    *,
    fx: FXRateProvider,
    clock: Clock,
    salary_kind: str = "BASE",
) -> SalaryComparison:
    def unknown(reason: str) -> SalaryComparison:
        return SalaryComparison("UNKNOWN", reason, policy.unknown_handling != "EXCLUDE")

    if salary is None or not salary.is_known:
        return unknown("salary_not_disclosed")
    if salary.original.currency not in SUPPORTED_CURRENCIES:
        return unknown("currency_not_supported")
    if salary_kind == "TOTAL":
        return unknown("base_pay_not_isolated")
    raw = (salary.original.raw_text or "").casefold()
    if policy.tax_basis != "UNKNOWN" and policy.tax_basis.casefold() not in raw.split():
        return unknown("tax_basis_not_comparable")
    cached = fx if isinstance(fx, CachedFX) else CachedFX(fx)
    if salary.original.currency != policy.currency:
        observed = await cached.get_rate(salary.original.currency or "", policy.currency)
        if observed and (
            not observed.rate.is_finite()
            or observed.rate <= 0
            or observed.rate_timestamp.tzinfo is None
            or observed.rate_timestamp > clock.now()
        ):
            return unknown("fx_rate_invalid")
    verdict = await evaluate(
        salary, {(policy.currency, policy.period.value): policy.amount}, False, cached, clock=clock
    )
    if verdict.outcome in {SalaryOutcome.SALARY_UNKNOWN, SalaryOutcome.STALE}:
        return unknown(verdict.reasons[0] if verdict.reasons else "salary_not_comparable")
    classification = {
        SalaryOutcome.ELIGIBLE: "PASSES_CONFIRMED",
        SalaryOutcome.REVIEW: "POSSIBLY_MATCHES",
        SalaryOutcome.REJECT: "BELOW_MINIMUM",
    }[verdict.outcome]
    rate = cached.rates.get((salary.original.currency or "", policy.currency))
    if rate and (not rate.rate.is_finite() or rate.rate <= 0 or rate.rate_timestamp > clock.now()):
        return unknown("fx_rate_invalid")
    if rate and policy.fx_version not in {
        "latest",
        f"{rate.source}:{rate.rate_timestamp.isoformat()}",
    }:
        return unknown("fx_version_not_available")
    return SalaryComparison(
        classification,
        verdict.floors[0].reason,
        classification != "BELOW_MINIMUM" or policy.minimum_or_preferred == "PREFERRED",
        rate,
        f"{policy.assumptions_version}:{stable_hash(str(asdict(salary.assumptions)))[:12]}",
        asdict(salary.assumptions),
    )
