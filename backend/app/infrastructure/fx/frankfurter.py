"""The Frankfurter FX provider (spec §56).

Frankfurter is the one provider in `FXSettings` that needs no
credential, so it is the one a local-first deployment can
actually use. `GET /{date}?from=BASE&to=QUOTE` answers with the
rate the ECB published on that date, and the answer carries the
date it was published: that is the `rate_timestamp` this
provider reports, never the moment the request was made.

The rules that make it safe to hand a floor to:

* **No rate is invented.** A pair the API does not quote answers
  `None`, which the salary policy turns into `SALARY_UNKNOWN` -
  the same honest answer as having no provider at all. A
  hard-coded rate here would be indistinguishable from a real
  one downstream and no test could disprove it.
* **An unrecognised payload is not a rate.** The response is
  parsed into a `Decimal` from the quoted string and rejected
  outright if anything is missing, so a truncated or error
  payload can never become `1.0`.
* **The clock is injected.** `fetched_at` comes from the caller's
  `Clock`; only the published date is read from the response.
* **Errors are classified, not swallowed.** A transport failure
  is `TransientError` (retry it), a 4xx or a malformed body is
  `PermanentError` (retrying cannot succeed). Neither is turned
  into a rate.

**Currency coverage - and the ordering rule it implies.** Frankfurter
publishes ECB reference rates, so `supports` answers from the same
`/currencies` list the API serves rather than from a local table: an
EGP-targeted floor is answerable only if that list contains EGP, and
today it does not, because the ECB does not publish a reference rate
for the Egyptian pound. When a deployment's floors are in EGP, a
provider that can quote EGP must be registered *ahead of* this one in
`build_fx_provider`, so it is asked first and this provider's `None`
is only ever the last word. Registering Frankfurter alone is not an
error - it is a deployment whose EGP floors silently evaluate to
`SALARY_UNKNOWN` and skip the salary comparison.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from app.domain.common.clock import Clock, SystemClock
from app.domain.common.errors import PermanentError, TransientError
from app.domain.common.money import normalize_rate_pair
from app.domain.ports import FXRate

#: The public API. `frankfurter.dev` is the same service; the host is a
#: constructor argument so a test can point the provider at a stub and a
#: deployment can pin the mirror it trusts.
DEFAULT_BASE_URL = "https://api.frankfurter.app"

#: The provider's own name, recorded on every rate as provenance.
NAME = "frankfurter"

#: Bounded so a hanging upstream cannot hold a discovery run open: this
#: provider is called inside a salary filter, once per cross-currency
#: posting.
DEFAULT_TIMEOUT_SECONDS = 10.0


class FrankfurterRateProvider:
    """`FXRateProvider` over the Frankfurter public API."""

    #: The provider's own name, recorded on every rate as provenance
    #: (spec §56). A class attribute, so it is part of the port's
    #: contract rather than a value a caller has to remember to set.
    name = NAME

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        base_url: str = DEFAULT_BASE_URL,
        clock: Clock | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._client = client
        self._owns_client = client is None
        self._base_url = base_url.rstrip("/")
        self._clock: Clock = clock or SystemClock()
        self._timeout = timeout

    @property
    def requires_credentials(self) -> bool:
        """Frankfurter publishes ECB reference rates with no key."""
        return False

    async def is_configured(self) -> bool:
        """Always: the provider needs nothing this process has to hold."""
        return True

    async def supports(self, base: str, quote: str) -> bool:
        """Whether the pair is one this provider can quote at all.

        Frankfurter quotes the currencies the ECB publishes. The
        list is fetched rather than hard-coded, because a
        hard-coded currency list is a hard-coded fact about the
        world; a failure to fetch it answers `False`, which is the
        conservative direction - an unsupported pair is skipped
        instead of quoted.
        """
        if _same_currency(base, quote):
            return False
        currencies = await self._currencies()
        if currencies is None:
            return False
        return base.strip().upper() in currencies and quote.strip().upper() in currencies

    async def get_rate(self, base: str, quote: str) -> FXRate | None:
        """The published rate for `base`/`quote`, or `None`.

        `None` covers every case this provider cannot honestly
        answer - an identical pair, a currency the ECB does not
        publish, a pair the API omits from its response. None of
        them is a rate.
        """
        if _same_currency(base, quote):
            return None
        pair = normalize_rate_pair(base, quote)
        source_base, quote_code = pair.split("/")
        payload = await self._latest(source_base, quote_code)
        if payload is None:
            return None
        return _rate_of(payload, base=source_base, quote=quote_code, clock=self._clock)

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    # ------------------------------------------------------------------
    # The API
    # ------------------------------------------------------------------

    async def _latest(self, base: str, quote: str) -> dict[str, Any] | None:
        payload = await self._get(f"{self._base_url}/latest", {"from": base, "to": quote})
        if payload is None:
            return None
        if payload.get("base") != base:
            raise PermanentError(
                "frankfurter answered a different base currency than the one asked for",
                details={"requested": base, "answered": str(payload.get("base"))},
            )
        return payload

    async def _currencies(self) -> frozenset[str] | None:
        payload = await self._get(f"{self._base_url}/currencies", {})
        if payload is None:
            return None
        return frozenset(str(code).strip().upper() for code in payload)

    async def _get(self, url: str, params: dict[str, str]) -> dict[str, Any] | None:
        try:
            response = await self._http().get(url, params=params)
        except httpx.TransportError as exc:
            raise TransientError(
                f"frankfurter is unreachable: {type(exc).__name__}",
                details={"url": url},
            ) from exc
        if response.status_code == 404:
            # An unknown pair or an unsupported currency: not an error,
            # just no rate to quote.
            return None
        if response.status_code >= 500:
            raise TransientError(
                f"frankfurter returned {response.status_code}",
                details={"url": url, "status": response.status_code},
            )
        if response.status_code >= 400:
            raise PermanentError(
                f"frankfurter returned {response.status_code}",
                details={"url": url, "status": response.status_code},
            )
        return _object(response, url=url)

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._timeout, follow_redirects=True)
            self._owns_client = True
        return self._client


def _same_currency(base: str, quote: str) -> bool:
    return base.strip().upper() == quote.strip().upper()


def _object(response: httpx.Response, *, url: str) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError as exc:
        raise PermanentError(
            "malformed frankfurter payload: not JSON",
            details={"url": url},
        ) from exc
    if not isinstance(payload, dict):
        raise PermanentError(
            "malformed frankfurter payload: not an object",
            details={"url": url},
        )
    return payload


def _rate_of(payload: dict[str, Any], *, base: str, quote: str, clock: Clock) -> FXRate | None:
    """The rate this payload quotes, or `None` when it quotes none.

    Every field the port requires is checked before anything is
    built. A payload missing the quote, carrying a non-numeric
    value, or carrying no publication date is not a rate this
    provider is willing to report: without the date the salary
    policy cannot tell a fresh rate from a stale one, and a rate
    with no provenance is exactly what spec §56 forbids.
    """
    rates = payload.get("rates")
    if not isinstance(rates, dict):
        return None
    raw = rates.get(quote)
    if not isinstance(raw, int | float | str) or isinstance(raw, bool):
        return None
    try:
        rate = Decimal(str(raw))
    except InvalidOperation:
        return None
    if rate <= 0:
        return None
    published = _published_at(payload.get("date"))
    if published is None:
        return None
    return FXRate(
        base=base,
        quote=quote,
        rate=rate,
        rate_timestamp=published,
        source=NAME,
        fetched_at=clock.now(),
    )


def _published_at(value: Any) -> datetime | None:
    """The publication date the API reported, as a UTC instant.

    Midnight UTC: the API publishes a date, not a time, and a
    fabricated time of day would misrepresent the age of the
    rate by up to a day.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        published = date.fromisoformat(value.strip())
    except ValueError:
        return None
    return datetime.combine(published, time.min, tzinfo=UTC)


def build_frankfurter_provider(
    *,
    client: httpx.AsyncClient | None = None,
    clock: Clock | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> FrankfurterRateProvider:
    """The provider a deployment with no credential can wire."""
    return FrankfurterRateProvider(client=client, clock=clock, timeout=timeout)


__all__ = [
    "DEFAULT_BASE_URL",
    "DEFAULT_TIMEOUT_SECONDS",
    "NAME",
    "FrankfurterRateProvider",
    "build_frankfurter_provider",
]
