"""The Ashby boards adapter.

Ashby public boards need no authentication: the board
slug is the whole credential. The adapter maps the
public posting API onto `RawJob` and nothing else —
filtering, scoring and dedup happen in the application
layer, so this adapter can never decide what the
candidate sees.

The posting API returns a board's every posting in one
response, descriptions and compensation included, so
`search` is a single request and `get_job` resolves a
posting by matching the board's own payload against the
URL's posting id. There is no per-posting endpoint to
call, and inventing one would be a second request that
can only return what the first already carried.

The retry policy lives in the shared `sources.client`
helpers, so this adapter and the Greenhouse one cannot
drift apart on how a throttle is handled: 429 is
transient with capped exponential backoff and jitter, a
readable `Retry-After` is honoured, every other 4xx is
permanent and a 5xx is transient. Ashby rate-limits
repeated unauthenticated hits, which is also why the
shared client's 30s timeout is kept: the posting API
carries a multi-second server-side latency floor that a
shorter timeout would race.
"""

from __future__ import annotations

import asyncio
import math
import random
import re
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

import httpx

from app.domain.common.errors import PermanentError, TransientError
from app.domain.ports import JobQuery, RawJob
from app.infrastructure.sources.client import (
    MAX_BACKOFF_SECONDS,
    RateLimiter,
    Sleeper,
    backoff_for_response,
    build_source_client,
    sleep,
)

API = "https://api.ashbyhq.com/posting-api/job-board"
HOST = "api.ashbyhq.com"

#: How many times a 429 is retried before giving up.
MAX_RATE_LIMIT_RETRIES = 3
#: The backoff when a 429 carries no `Retry-After`.
DEFAULT_BACKOFF_SECONDS = 2.0

#: Annualization multipliers for the compensation intervals
#: Ashby states on each salary component. A component that
#: pays monthly must not be reported as a yearly figure,
#: so the interval is read, never assumed.
_INTERVAL_MULTIPLIERS: dict[str, float] = {
    "1 HOUR": 2080.0,
    "1 DAY": 260.0,
    "1 WEEK": 52.0,
    "2 WEEK": 26.0,
    "0.5 MONTH": 24.0,
    "1 MONTH": 12.0,
    "2 MONTH": 6.0,
    "3 MONTH": 4.0,
    "6 MONTH": 2.0,
    "1 YEAR": 1.0,
}

#: An Ashby job URL ends in the posting id, under the board slug.
_JOB_URL_PATTERN = re.compile(r"jobs\.ashbyhq\.com/([^/?#]+)/([^/?#]+)")

_Jitter = Callable[[], float]


#: How long one fetched board is reused by later queries of the same pass.
BOARD_CACHE_SECONDS = 120.0


class AshbySource:
    """The public posting API of one Ashby board."""

    name = "ashby"

    def __init__(
        self,
        board_slug: str,
        *,
        company: str = "",
        client: httpx.AsyncClient | None = None,
        rate_limit_per_host_rps: float = 0.5,
        monotonic: Callable[[], float] = time.monotonic,
        sleeper: Sleeper = sleep,
        jitter: _Jitter = random.random,
    ) -> None:
        self._board_slug = board_slug.strip()
        self._company = company
        self._client = client
        self._owns_client = client is None
        self._limiter = RateLimiter(rate_limit_per_host_rps, clock=monotonic, sleeper=sleeper)
        self._sleeper = sleeper
        self._jitter = jitter
        self._clock = monotonic
        self._board: tuple[float, list[RawJob]] | None = None
        self._board_lock = asyncio.Lock()

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return bool(self._board_slug)

    async def search(self, query: JobQuery) -> list[RawJob]:  # noqa: ARG002 - the Protocol signature
        """Every posting on the board, in one response.

        The posting API has no search or pagination
        parameters — a board is served whole — so the
        query's keywords and location are the application
        layer's to filter on, not this adapter's.
        """
        # One search pass asks every query wording of the same board, and
        # a board is served whole: reuse the answer for a short while
        # instead of fetching the identical payload once per query.
        async with self._board_lock:
            cached = self._board
            if cached is not None and self._clock() - cached[0] < BOARD_CACHE_SECONDS:
                return list(cached[1])
            jobs = await self._fetch_board()
            self._board = (self._clock(), jobs)
            return list(jobs)

    async def _fetch_board(self) -> list[RawJob]:
        await self._limiter.acquire(HOST)
        response = await self._request(
            "GET",
            f"{API}/{self._board_slug}",
            params={"includeCompensation": "true"},
        )
        payload = _json(response)
        listings = payload.get("jobs")
        if not isinstance(listings, list):
            raise PermanentError(
                "malformed Ashby board payload: jobs is not a list",
                details={"board": self._board_slug},
            )
        jobs: list[RawJob] = []
        for entry in listings:
            if not isinstance(entry, dict):
                raise PermanentError(
                    "malformed Ashby board payload: a posting is not an object",
                )
            if not str(entry.get("id", "")) or not str(entry.get("jobUrl", "")):
                # A posting without an id or URL has no stable
                # identity: the URL is the dedup key, and a blank
                # id would mint a dead link that still passes a
                # title-only filter.
                continue
            jobs.append(_job(entry, self._company))
        return jobs

    async def get_job(self, job_url: str) -> RawJob:
        """One posting by its canonical URL, description included.

        The posting API has no per-posting endpoint, so the
        board is fetched and the posting matched by the id in
        the URL — the same payload, one request, no invented
        endpoint.
        """
        board_slug, posting_id = _slug_and_id_from_url(job_url)
        if board_slug != self._board_slug:
            raise PermanentError(
                "the URL names a different Ashby board",
                details={"url": job_url, "board": self._board_slug},
            )
        await self._limiter.acquire(HOST)
        response = await self._request(
            "GET",
            f"{API}/{self._board_slug}",
            params={"includeCompensation": "true"},
        )
        payload = _json(response)
        listings = payload.get("jobs")
        if not isinstance(listings, list):
            raise PermanentError(
                "malformed Ashby board payload: jobs is not a list",
                details={"board": self._board_slug},
            )
        for entry in listings:
            if isinstance(entry, dict) and str(entry.get("id", "")) == posting_id:
                return _job(entry, self._company)
        raise PermanentError(
            "no Ashby posting with that id on this board",
            details={"url": job_url, "board": self._board_slug},
        )

    async def supports_application(self) -> bool:
        """Ashby boards carry their own application flow."""
        return True

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = build_source_client()
            self._owns_client = True
        return self._client

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        """One request, with a throttle handled the way Ashby is.

        A 429 is retried a bounded number of times — the delay
        comes from the response's own `Retry-After`, or from a
        capped exponential with jitter when it states none — and
        a throttle that never clears is a `TransientError`: the
        caller's policy decides whether to try again, and this
        adapter never mistakes a pause for a fault.
        """
        for attempt in range(MAX_RATE_LIMIT_RETRIES):
            try:
                response = await self._http().request(method, url, params=params)
            except httpx.TransportError as exc:
                raise TransientError(
                    f"Ashby request failed: {exc}",
                    details={"url": url},
                ) from exc
            if response.status_code == 429:
                if attempt == MAX_RATE_LIMIT_RETRIES - 1:
                    break
                await self._sleeper(
                    backoff_for_response(
                        response,
                        DEFAULT_BACKOFF_SECONDS,
                        attempt,
                        cap=MAX_BACKOFF_SECONDS,
                        rng=self._jitter,
                    )
                )
                continue
            if response.status_code >= 500:
                raise TransientError(
                    f"Ashby returned {response.status_code}",
                    details={"url": url, "status": response.status_code},
                )
            if response.status_code >= 400:
                raise PermanentError(
                    f"Ashby returned {response.status_code}",
                    details={"url": url, "status": response.status_code},
                )
            return response
        raise TransientError(
            "Ashby rate limit did not clear",
            details={"url": url, "retries": MAX_RATE_LIMIT_RETRIES},
        )


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError as exc:
        raise PermanentError(
            "malformed Ashby payload: not JSON",
            details={"url": str(response.url)},
        ) from exc
    if not isinstance(payload, dict):
        raise PermanentError(
            "malformed Ashby payload: not an object",
            details={"url": str(response.url)},
        )
    return payload


def _slug_and_id_from_url(job_url: str) -> tuple[str, str]:
    match = _JOB_URL_PATTERN.search(job_url)
    if match is None:
        raise PermanentError(
            "not an Ashby job URL: no board slug and posting id",
            details={"url": job_url},
        )
    return match.group(1), match.group(2)


def _job(entry: dict[str, Any], company: str) -> RawJob:
    salary_raw, currency_raw = _compensation(entry)
    return RawJob(
        source="ashby",
        external_id=str(entry.get("id", "")),
        url=str(entry.get("jobUrl", "")),
        title=str(entry.get("title", "")),
        description_html=str(entry.get("descriptionPlain") or ""),
        company_raw=company,
        location_raw=_location(entry),
        remote=_remote(entry),
        salary_raw=salary_raw,
        currency_raw=currency_raw,
        posted_at=_datetime(entry.get("publishedAt")),
        tags=(),
        raw=dict(entry),
    )


def _compensation(job: dict[str, Any]) -> tuple[str | None, str | None]:
    """The posting's salary range and currency, from its compensation.

    Ashby's posting API nests the numbers under
    `compensationTiers[].components[]`: a `Salary` component
    carries the role's range, while `EquityPercentage` and
    bonus components carry `summary` text instead and must not
    be read as a range. Only a component that states a readable
    interval and at least one bound is a candidate, and the
    widest range wins, because a board can post several salary
    components for one role and the widest is the role's band.

    The flat shape — the numbers on the compensation object
    itself — is still accepted, because hand-built payloads
    and older fixtures use it; there a missing interval means
    a yearly figure, which is the only default this function
    ever makes.
    """
    compensation = job.get("compensation")
    if not isinstance(compensation, dict):
        return None, None
    components = _salary_components(compensation)
    if components:
        component = max(components, key=_component_span)
        # A nested component states its own interval, and one
        # without it was already refused above: annualizing a
        # monthly figure as a yearly one would misstate the
        # salary by an order of magnitude.
        return _annualized(component, component.get("interval"))
    return _annualized(compensation, compensation.get("interval") or "1 YEAR")


def _salary_components(compensation: dict[str, Any]) -> list[dict[str, Any]]:
    tiers = compensation.get("compensationTiers")
    if not isinstance(tiers, list):
        return []
    components: list[dict[str, Any]] = []
    for tier in tiers:
        if not isinstance(tier, dict):
            continue
        for component in tier.get("components") or []:
            if not isinstance(component, dict):
                continue
            if str(component.get("compensationType") or "").lower() != "salary":
                continue
            if not _has_bound(component) or not _readable_interval(component.get("interval")):
                continue
            components.append(component)
    return components


def _has_bound(component: dict[str, Any]) -> bool:
    return (
        _number(component.get("minValue")) is not None
        or _number(component.get("maxValue")) is not None
    )


def _readable_interval(value: Any) -> bool:
    return isinstance(value, str) and value.strip() in _INTERVAL_MULTIPLIERS


def _component_span(component: dict[str, Any]) -> float:
    low = _number(component.get("minValue"))
    high = _number(component.get("maxValue"))
    top = high if high is not None else (low if low is not None else 0.0)
    bottom = low if low is not None else (high if high is not None else 0.0)
    return top - bottom


def _annualized(
    component: dict[str, Any],
    interval: Any,
) -> tuple[str | None, str | None]:
    """The component's range projected onto a year, as text.

    The multiplier comes from the component's own stated
    interval, so a monthly band is annualized and a yearly
    one is left alone. A single bound is still a salary: the
    range is open-ended rather than absent.
    """
    multiplier = _INTERVAL_MULTIPLIERS.get(interval.strip()) if isinstance(interval, str) else None
    if multiplier is None:
        return None, None
    low = _number(component.get("minValue"))
    high = _number(component.get("maxValue"))
    if low is None and high is None:
        return None, None
    bounds = [bound * multiplier for bound in (low, high) if bound is not None]
    if len(bounds) == 2:
        salary_raw = f"{_figure(min(bounds))}-{_figure(max(bounds))}"
    else:
        salary_raw = _figure(bounds[0])
    currency = component.get("currencyCode")
    currency_raw = currency.strip() if isinstance(currency, str) and currency.strip() else None
    return salary_raw, currency_raw


def _number(value: Any) -> float | None:
    """A non-negative finite number, or `None`.

    Malformed compensation values must not propagate: a board
    that posts a string where a number belongs yields an
    unknown salary, not an error, because the salary is
    optional enrichment.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        if not value.strip():
            return None
        try:
            number = float(value)
        except ValueError:
            return None
    elif isinstance(value, (int, float)):
        number = float(value)
    else:
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return number


def _figure(bound: float) -> str:
    return str(int(bound)) if bound.is_integer() else str(bound)


def _location(job: dict[str, Any]) -> str | None:
    """The posting's whole location, primary and secondary.

    Ashby puts extra hiring regions in `secondaryLocations`,
    and a remote work model in `workplaceType` separately
    from `location`, which keeps naming the office city even
    for a fully remote role. Folding only the location string
    would therefore render a remote posting as its HQ city
    alone, so the work model is appended as "Remote" whenever
    the posting states one and no part of the location already
    does.
    """
    parts = _stated_locations(job)
    if _remote(job) is True and not _names_remote(parts):
        parts.append("Remote")
    # Deduped, because a secondary location can repeat the
    # primary's country, and a location string is display
    # text, not a set.
    return " · ".join(dict.fromkeys(parts)) or None


def _stated_locations(job: dict[str, Any]) -> list[str]:
    parts: list[str] = []
    location = job.get("location")
    if isinstance(location, str) and location.strip():
        parts.append(location.strip())
    address = job.get("address")
    parts.extend(_postal_parts(address, parts))
    parts.extend(_secondary_parts(job.get("secondaryLocations")))
    return parts


def _postal_parts(address: Any, known: list[str]) -> list[str]:
    postal = address.get("postalAddress") if isinstance(address, dict) else None
    if not isinstance(postal, dict):
        return []
    parts: list[str] = []
    for key in ("addressLocality", "addressCountry"):
        value = postal.get(key)
        if not (isinstance(value, str) and value.strip()):
            continue
        # "London, United Kingdom" already names its country;
        # appending it again would only repeat it.
        if key == "addressCountry" and _names_country(known + parts, value.strip()):
            continue
        parts.append(value.strip())
    return parts


def _secondary_parts(secondary: Any) -> list[str]:
    if not isinstance(secondary, list):
        return []
    parts: list[str] = []
    for entry in secondary:
        if not isinstance(entry, dict):
            continue
        name = entry.get("location")
        if isinstance(name, str) and name.strip():
            parts.append(name.strip())
        parts.extend(_postal_parts(entry.get("address"), []))
    return parts


def _names_country(parts: list[str], country: str) -> bool:
    return any(country.lower() in part.lower() for part in parts)


def _names_remote(parts: list[str]) -> bool:
    return any("remote" in part.lower() for part in parts)


def _remote(job: dict[str, Any]) -> bool | None:
    """The posting's work model.

    `workplaceType` wins whenever it is present: the two
    fields can disagree, and boards in the wild carry
    `isRemote: true` together with `workplaceType: "Hybrid"`
    for office-anchored roles. Trusting `isRemote` alone
    would label those "Remote" and defeat a remote-only
    filter.
    """
    workplace = job.get("workplaceType")
    if isinstance(workplace, str) and workplace.strip():
        return workplace.strip().lower() == "remote"
    is_remote = job.get("isRemote")
    if isinstance(is_remote, bool):
        return is_remote
    return None


def _datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


__all__ = ["AshbySource"]
