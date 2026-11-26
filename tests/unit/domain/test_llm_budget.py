from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.domain.llm_budget import (
    BudgetExceeded,
    BudgetScope,
    CostQuote,
    PriceSchedule,
    PriceUnknown,
)


def test_decimal_quote_and_unknown_price():
    price = PriceSchedule(Decimal("0.000001"), Decimal("0.000003"), "catalog-v1")
    quote = price.quote("model", 100, 200)
    assert quote.maximum == Decimal("0.000700")
    assert quote.price_version == "catalog-v1"
    with pytest.raises(PriceUnknown):
        PriceSchedule(Decimal(-1), Decimal(0), "invalid")


def test_caps_are_inclusive_and_never_round_down():
    quote = CostQuote("model", Decimal("0.40"), "v1")
    quote.check(Decimal("1.60"), Decimal("2.00"), "run")
    with pytest.raises(BudgetExceeded):
        quote.check(Decimal("1.6000000001"), Decimal("2.00"), "run")
    assert (
        BudgetScope(
            "candidate", "run", "app", datetime(2026, 10, 26, tzinfo=UTC)
        ).day.isoformat()
        == "2026-10-26"
    )
