"""The Lever boards adapter (spec §11, §24).

Lever public boards need no authentication: the
company handle is the whole credential. The adapter
maps the public postings API onto `RawJob` and
nothing else — filtering, scoring and dedup happen
in the application layer, so this adapter can never
decide what the candidate sees.

The postings endpoint serves a whole board in one
response and has no search or pagination parameters,
so `search` returns the company's postings and the
application layer does the filtering; `get_job`
resolves one posting through the single-posting
endpoint, description included.

The retry policy lives in the shared `sources.client`
helpers, so this adapter and the Greenhouse one
cannot drift apart on how a throttle is handled:
429 is transient with capped exponential backoff and
jitter, a readable `Retry-After` is honoured, every
other 4xx is permanent and a 5xx is transient.
"""

from __future__ import annotations

import random
import re
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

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

POSTINGS_API = "https://api.lever.co/v0/postings"
HOST = "api.lever.co"

#: How many times a 429 is retried before giving up.
MAX_RATE_LIMIT_RETRIES = 3
#: The backoff when a 429 carries no `Retry-After`.
DEFAULT_BACKOFF_SECONDS = 2.0

#: A Lever job URL ends in the posting id.
_JOB_ID_PATTERN = re.compile(r"/([^/]+)/?$")

_Jitter = Callable[[], float]


class LeverSource:
    """The public postings API of one Lever board."""

    name = "lever"

    def __init__(
        self,
        company: str,
        *,
        client: httpx.AsyncClient | None = None,
        rate_limit_per_host_rps: float = 0.5,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Sleeper = sleep,
        jitter: _Jitter = random.random,
    ) -> None:
        self._company = company
        self._client = client
        self._owns_client = client is None
        self._limiter = RateLimiter(rate_limit_per_host_rps, clock=clock, sleeper=sleeper)
        self._sleeper = sleeper
        self._jitter = jitter

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return bool(self._company)

    async def search(self, query: JobQuery) -> list[RawJob]:  # noqa: ARG002 - the Protocol signature
        """Every posting on the board, in one response.

        The postings endpoint has no search or
        pagination parameters — a board is served
        whole — so the query's keywords and location
        are the application layer's to filter on, not
        this adapter's.
        """
        await self._limiter.acquire(HOST)
        response = await self._request(
            "GET",
            f"{POSTINGS_API}/{self._company}",
            params={"mode": "json"},
        )
        postings = _json(response)
        if not isinstance(postings, list):
            raise PermanentError(
                "malformed Lever payload: not an array of postings",
                details={"url": str(response.url)},
            )
        return [_listing_job(entry, self._company) for entry in postings]

    async def get_job(self, job_url: str) -> RawJob:
        """The full posting, description included."""
        posting_id = _posting_id_from_url(job_url)
        await self._limiter.acquire(HOST)
        response = await self._request(
            "GET",
            f"{POSTINGS_API}/{self._company}/{posting_id}",
            params={"mode": "json"},
        )
        payload = _json(response)
        if not isinstance(payload, dict):
            raise PermanentError(
                "malformed Lever payload: not a posting object",
                details={"url": str(response.url)},
            )
        return _detailed_job(payload, job_url, self._company)

    async def supports_application(self) -> bool:
        """Lever boards carry their own application flow."""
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
        """One request, with a throttle handled the way Lever is.

        A 429 is retried a bounded number of times — the
        delay comes from the response's own `Retry-After`,
        or from a capped exponential with jitter when it
        states none — and a throttle that never clears is
        a `TransientError`: the caller's policy decides
        whether to try again, and this adapter never
        mistakes a pause for a fault.
        """
        for attempt in range(MAX_RATE_LIMIT_RETRIES):
            try:
                response = await self._http().request(method, url, params=params)
            except httpx.TransportError as exc:
                raise TransientError(
                    f"Lever request failed: {exc}",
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
                    f"Lever returned {response.status_code}",
                    details={"url": url, "status": response.status_code},
                )
            if response.status_code >= 400:
                raise PermanentError(
                    f"Lever returned {response.status_code}",
                    details={"url": url, "status": response.status_code},
                )
            return response
        raise TransientError(
            "Lever rate limit did not clear",
            details={"url": url, "retries": MAX_RATE_LIMIT_RETRIES},
        )


def _json(response: httpx.Response) -> Any:
    try:
        payload = response.json()
    except ValueError as exc:
        raise PermanentError(
            "malformed Lever payload: not JSON",
            details={"url": str(response.url)},
        ) from exc
    return payload


def _posting_id_from_url(job_url: str) -> str:
    """The posting id, which is the URL path's last segment.

    `hostedUrl` may live on the employer's own domain
    (`{company}.lever.co/jobs/{id}`) or on the shared
    `jobs.lever.co/{company}/{id}` host, so only the
    path is trusted to carry the id, never the host.
    """
    path = urlparse(job_url).path
    match = _JOB_ID_PATTERN.search(path)
    if match is None:
        raise PermanentError(
            "not a Lever job URL: no posting id",
            details={"url": job_url},
        )
    return match.group(1)


def _listing_job(entry: Any, company: str) -> RawJob:
    if not isinstance(entry, dict):
        raise PermanentError(
            "malformed Lever payload: a posting is not an object",
        )
    location = _location(entry)
    return RawJob(
        source="lever",
        external_id=str(entry.get("id", "")),
        url=str(entry.get("hostedUrl", "")),
        title=str(entry.get("text", "")),
        description_html=_html(entry.get("descriptionHtml")),
        company_raw=company,
        location_raw=location,
        remote=_is_remote(location),
        posted_at=_datetime(entry.get("postedAt")),
        tags=_tags(entry.get("categories")),
        raw=dict(entry),
    )


def _detailed_job(payload: dict[str, Any], job_url: str, company: str) -> RawJob:
    location = _location(payload)
    return RawJob(
        source="lever",
        external_id=str(payload.get("id", "")),
        url=job_url,
        title=str(payload.get("text", "")),
        description_html=_html(payload.get("descriptionHtml")),
        company_raw=company,
        location_raw=location,
        remote=_is_remote(location),
        posted_at=_datetime(payload.get("postedAt")),
        tags=_tags(payload.get("categories")),
        raw=dict(payload),
    )


def _html(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _location(payload: dict[str, Any]) -> str | None:
    """The posting's location: `categories.location`, or `location`."""
    categories = payload.get("categories")
    if isinstance(categories, dict):
        location = categories.get("location")
        if isinstance(location, str) and location.strip():
            return location.strip()
    location = payload.get("location")
    if isinstance(location, str) and location.strip():
        return location.strip()
    return None


def _is_remote(location: str | None) -> bool | None:
    if location is None:
        return None
    return "remote" in location.lower()


def _tags(categories: Any) -> tuple[str, ...]:
    """The posting's categories, minus the location one.

    Every other category (`team`, `commitment`,
    `workplaceType`, ...) is a tag the board itself
    assigned, so it is carried as-is rather than
    re-derived from the description.
    """
    if not isinstance(categories, dict):
        return ()
    tags: list[str] = []
    for key, value in categories.items():
        if key == "location":
            continue
        if isinstance(value, str) and value.strip():
            tags.append(value.strip())
        elif isinstance(value, list):
            tags.extend(str(item) for item in value if str(item).strip())
    return tuple(tags)


def _datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


__all__ = ["LeverSource"]
