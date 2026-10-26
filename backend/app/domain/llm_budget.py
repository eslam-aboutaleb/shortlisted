"""Immutable USD accounting contracts. Unknown prices never mean free calls."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_CEILING, Decimal
from typing import Any, Protocol

from app.domain.common.errors import BlockedError


class PriceUnknown(BlockedError):  # noqa: N818 - published budget decision name
    code = "PRICE_UNKNOWN"

    def __init__(self) -> None:
        super().__init__("Model pricing is unavailable; no provider call was made.", rule=self.code)


class BudgetExceeded(BlockedError):  # noqa: N818 - published budget decision name
    code = "BUDGET_BLOCKED"

    def __init__(self, scope: str = "daily") -> None:
        super().__init__(f"The {scope} model spending limit would be exceeded.", rule=self.code)


@dataclass(frozen=True)
class BudgetScope:
    candidate_id: str
    run_id: str | None = None
    application_id: str | None = None
    at: datetime | None = None

    @property
    def day(self) -> date:
        return (self.at or datetime.now(UTC)).astimezone(UTC).date()


@dataclass(frozen=True)
class CostQuote:
    model: str
    maximum: Decimal
    price_version: str

    def __post_init__(self) -> None:
        if not self.maximum.is_finite() or self.maximum < 0:
            raise PriceUnknown()
        object.__setattr__(
            self,
            "maximum",
            self.maximum.quantize(Decimal("0.0000000000000001"), rounding=ROUND_CEILING),
        )

    def check(self, used: Decimal, cap: Decimal, scope: str) -> None:
        if used + self.maximum > cap:
            raise BudgetExceeded(scope)


@dataclass(frozen=True)
class PriceSchedule:
    input_per_token: Decimal
    output_per_token: Decimal
    version: str

    def __post_init__(self) -> None:
        if not all(p.is_finite() and p >= 0 for p in (self.input_per_token, self.output_per_token)):
            raise PriceUnknown()

    def quote(self, model: str, inputs: int, outputs: int) -> CostQuote:
        if inputs < 0 or outputs < 0:
            raise PriceUnknown()
        return CostQuote(
            model, self.input_per_token * inputs + self.output_per_token * outputs, self.version
        )


class BudgetLedger(Protocol):
    async def reserve(self, scope: BudgetScope, quote: CostQuote, key: str) -> str: ...
    async def reconcile(self, reservation: str, actual: Decimal | None) -> None: ...
    async def deny(self, scope: BudgetScope, model: str, reason: str) -> None: ...
    async def status(self, scope: BudgetScope) -> dict[str, Any]: ...
