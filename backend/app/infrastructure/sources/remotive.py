"""The Remotive board-wide source.

Remotive is a remote-jobs aggregator, not an
ATS: its public API serves one board-wide
feed of remote postings from every employer
that posts through it, with no tenant and
no authentication. The adapter maps that
feed onto `RawJob` and nothing else —
filtering, scoring and dedup happen in the
application layer, so this adapter can
never decide what the candidate sees.

The full feed is fetched rather than the
API's own `?search=` endpoint, because that
search is a substring match that misses
titles like "ML Engineer"; narrowing is the
application layer's job, and a narrow
server-side match would silently drop
postings a wider client-side match would
keep.

Every posting on this feed is remote —
that is the feed's definition — so `remote`
is `True` rather than `None`. The salary
text is carried as the feed states it, with
no currency inferred from a bare `$`: the
feed names no currency code, and the
application layer's salary parser reads the
symbol from the text itself.

The retry policy lives in the shared
`sources.client` helpers, so this adapter
and the Greenhouse one cannot drift apart
on how a throttle is handled: 429 is
transient with capped exponential backoff
and jitter, a readable `Retry-After` is
honoured, every other 4xx is permanent and
a 5xx is transient.
"""

from __future__ import annotations

import random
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

BASE_URL = "https://remotive.com/api"

#: How many times a 429 is retried before giving up.
MAX_RATE_LIMIT_RETRIES = 3
#: The backoff when a 429 carries no `Retry-After`.
DEFAULT_BACKOFF_SECONDS = 2.0

_Jitter = Callable[[], float]


class RemotiveSource:
    """The board-wide Remotive remote-jobs feed."""

    name = "remotive"

    def __init__(
        self,
        *,
        base_url: str = BASE_URL,
        client: httpx.AsyncClient | None = None,
        rate_limit_per_host_rps: float = 0.5,
        monotonic: Callable[[], float] = time.monotonic,
        sleeper: Sleeper = sleep,
        jitter: _Jitter = random.random,
    ) -> None:
        self._endpoint = f"{base_url.rstrip('/')}/remote-jobs"
        self._client = client
        self._owns_client = client is None
        self._limiter = RateLimiter(rate_limit_per_host_rps, clock=monotonic, sleeper=sleeper)
        self._sleeper = sleeper
        self._jitter = jitter

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        """The feed is board-wide: it needs no tenant and no key."""
        return True

    async def search(self, query: JobQuery) -> list[RawJob]:  # noqa: ARG002 - the Protocol signature
        """Every remote posting on the feed, in one response.

        The feed has no pagination to walk and no
        narrowing worth using, so the query's
        keywords and location are the application
        layer's to filter on, not this adapter's.
        """
        await self._limiter.acquire(self._host())
        response = await self._request("GET", self._endpoint)
        payload = _json(response)
        listings = payload.get("jobs")
        if not isinstance(listings, list):
            raise PermanentError(
                "malformed Remotive payload: jobs is not a list",
                details={"url": self._endpoint},
            )
        jobs: list[RawJob] = []
        for entry in listings:
            if not isinstance(entry, dict):
                raise PermanentError(
                    "malformed Remotive payload: a job is not an object",
                )
            job = _job(entry)
            if job is not None:
                jobs.append(job)
        return jobs

    async def get_job(self, job_url: str) -> RawJob:
        """One posting by its URL, description included.

        The feed carries every posting with its
        description, so the feed is fetched and
        the posting matched by its own URL — the
        same payload, one request, no invented
        endpoint.
        """
        await self._limiter.acquire(self._host())
        response = await self._request("GET", self._endpoint)
        payload = _json(response)
        listings = payload.get("jobs")
        if not isinstance(listings, list):
            raise PermanentError(
                "malformed Remotive payload: jobs is not a list",
                details={"url": self._endpoint},
            )
        for entry in listings:
            if isinstance(entry, dict) and str(entry.get("url", "")) == job_url:
                job = _job(entry)
                if job is not None:
                    return job
        raise PermanentError(
            "no Remotive posting with that URL",
            details={"url": job_url},
        )

    async def supports_application(self) -> bool:
        """Remotive is an aggregator: its postings apply on the employer's
        own page, whose flow this adapter does not drive."""
        return False

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = build_source_client()
            self._owns_client = True
        return self._client

    def _host(self) -> str:
        return urlparse(self._endpoint).hostname or "remotive.com"

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        """One request, with a throttle handled the way Remotive is.

        A 429 is retried a bounded number of times — the
        delay comes from the response's own
        `Retry-After`, or from a capped exponential with
        jitter when it states none — and a throttle that
        never clears is a `TransientError`: the caller's
        policy decides whether to try again, and this
        adapter never mistakes a pause for a fault.
        """
        for attempt in range(MAX_RATE_LIMIT_RETRIES):
            try:
                response = await self._http().request(method, url, params=params)
            except httpx.TransportError as exc:
                raise TransientError(
                    f"Remotive request failed: {exc}",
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
                    f"Remotive returned {response.status_code}",
                    details={"url": url, "status": response.status_code},
                )
            if response.status_code >= 400:
                raise PermanentError(
                    f"Remotive returned {response.status_code}",
                    details={"url": url, "status": response.status_code},
                )
            return response
        raise TransientError(
            "Remotive rate limit did not clear",
            details={"url": url, "retries": MAX_RATE_LIMIT_RETRIES},
        )


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError as exc:
        raise PermanentError(
            "malformed Remotive payload: not JSON",
            details={"url": str(response.url)},
        ) from exc
    if not isinstance(payload, dict):
        raise PermanentError(
            "malformed Remotive payload: not an object",
            details={"url": str(response.url)},
        )
    return payload


def _job(entry: dict[str, Any]) -> RawJob | None:
    title = str(entry.get("title") or "").strip()
    url = str(entry.get("url") or "").strip()
    if not title or not url:
        # A posting without a title or URL is not
        # one a candidate could act on, so it is
        # dropped rather than emitted half-formed.
        return None
    tags = entry.get("tags")
    return RawJob(
        source="remotive",
        external_id=str(entry.get("id") or url),
        url=url,
        title=title,
        description_html=str(entry.get("description") or ""),
        company_raw=str(entry.get("company_name") or ""),
        location_raw=str(entry.get("candidate_required_location") or "") or None,
        remote=True,
        salary_raw=str(entry.get("salary") or "") or None,
        currency_raw=None,
        posted_at=_datetime(entry.get("publication_date")),
        tags=(
            tuple(str(tag) for tag in tags if isinstance(tag, str))
            if isinstance(tags, list)
            else ()
        ),
        raw=dict(entry),
    )


def _datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


__all__ = ["RemotiveSource"]
