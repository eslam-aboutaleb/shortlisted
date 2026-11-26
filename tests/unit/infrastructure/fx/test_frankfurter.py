"""Infrastructure: fx (spec §56).

These tests cover the part of the FX contract that decides whether an
EGP-targeted floor is ever compared: whether a provider can quote a
pair *at all*. Frankfurter publishes ECB reference rates, so its answer
comes from the API's own currency list rather than from a table inside
this repository - a hard-coded currency list is a hard-coded fact about
the world, and it goes stale without anyone noticing.

That is also the ordering rule for a deployment whose floors are in
EGP: an EGP-capable provider must be registered ahead of Frankfurter so
it is asked first. Registering Frankfurter alone is not a crash - it is
a deployment whose EGP floors silently evaluate to `SALARY_UNKNOWN` and
skip the salary comparison, which is why it is pinned here instead of
left to documentation.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
import pytest

from app.domain.common.errors import TransientError
from app.domain.ports import FXRate
from app.infrastructure.fx.frankfurter import (
    FrankfurterRateProvider,
    build_frankfurter_provider,
)

pytestmark = pytest.mark.unit

#: The currencies the ECB publishes a reference rate for. EGP is not
#: among them, which is the whole point of the test below.
ECB_CURRENCIES: dict[str, str] = {
    "USD": "US Dollar",
    "GBP": "British Pound",
    "EUR": "Euro",
}

ECB_BODY: dict[str, Any] = {
    "amount": 1.0,
    "base": "USD",
    "date": "2024-06-01",
    "rates": {"GBP": 0.79},
}


def _client(handler: Any) -> httpx.AsyncClient:
    """A transport with no network: the handler is the API."""
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _provider(handler: Any) -> FrankfurterRateProvider:
    return FrankfurterRateProvider(client=_client(handler))


def test_frankfurter_is_the_provider_that_needs_no_credential() -> None:
    provider = _provider(lambda request: httpx.Response(200, json=ECB_BODY))
    assert provider.requires_credentials is False
    assert provider.name == "frankfurter"


async def test_frankfurter_cannot_quote_a_pair_the_ecb_does_not_publish() -> None:
    """`None` for EGP, because the ECB publishes no reference rate for it.

    The salary policy turns this answer into `SALARY_UNKNOWN`, which
    skips the salary comparison rather than guessing a rate. A
    deployment with EGP floors must register a provider that can quote
    EGP ahead of this one.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/currencies"):
            return httpx.Response(200, json=ECB_CURRENCIES)
        return httpx.Response(404, json={"error": "unknown"})

    provider = _provider(handler)
    assert await provider.supports("USD", "EGP") is False
    assert await provider.supports("EGP", "USD") is False
    assert await provider.supports("USD", "GBP") is True
    assert await provider.get_rate("USD", "EGP") is None


async def test_frankfurter_answers_a_pair_its_currency_list_contains() -> None:
    """What the list contains is what the provider will quote.

    The timestamp is the ECB's publication date, not the moment of the
    request: rate staleness is a fact about the market, not about this
    process.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/currencies"):
            return httpx.Response(200, json=ECB_CURRENCIES)
        return httpx.Response(200, json=ECB_BODY)

    provider = _provider(handler)
    rate = await provider.get_rate("USD", "GBP")
    assert rate is not None
    assert (rate.base, rate.quote) == ("USD", "GBP")
    assert rate.rate == Decimal("0.79")
    assert rate.rate_timestamp == datetime(2024, 6, 1, tzinfo=UTC)
    assert rate.source == "frankfurter"
    assert isinstance(rate, FXRate)


async def test_an_unreadable_currency_list_means_no_pair_is_supported() -> None:
    """A failed capability check is a `False`, never an assumed rate.

    A transport error is classified as `TransientError` (retry it) and a
    404 on the list is "no list at all"; either way nothing quotes, so
    the salary policy answers `SALARY_UNKNOWN` instead of comparing
    against a rate this provider never had.
    """

    def not_found(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": "unknown"})

    provider = _provider(not_found)
    assert await provider.supports("USD", "GBP") is False

    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no dns", request=request)

    provider = _provider(unreachable)
    with pytest.raises(TransientError):
        await provider.supports("USD", "GBP")


def test_build_frankfurter_provider_wires_the_documented_defaults() -> None:
    provider = build_frankfurter_provider(
        client=_client(lambda request: httpx.Response(200))
    )
    assert provider.name == "frankfurter"
    assert provider.requires_credentials is False
