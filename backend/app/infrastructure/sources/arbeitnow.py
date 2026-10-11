"""The Arbeitnow board-wide source.

Arbeitnow is a job aggregator, not an
ATS: its public API serves one board-wide
feed of postings from every employer that
posts through it, with no tenant and no
authentication. The adapter maps that
feed onto `RawJob` and nothing else —
filtering, scoring and dedup happen in
the application layer, so this adapter
can never decide what the candidate sees.

The feed is paginated, newest first, a
hundred postings per page. Pages are
requested directly as `?page=N` and never
by following the response's `links.next`,
because the API echoes a rotating
featured `?search=` term into that link,
and following it would narrow the board
the caller asked to see. The loop stops
at a short page — the feed's own
end-of-results signal — or at the page
cap, so a board that grows cannot turn
into an open-ended request loop.

A posting's URL must be an absolute
https link on arbeitnow's own host: the
board always serves postings there, so an
off-host URL is untrusted and the entry
is dropped rather than emitted with a
link this board did not vouch for.

The retry policy lives in the shared
`sources.client` helpers, so this adapter
and the Greenhouse one cannot drift apart
on how a throttle is handled: 429 is
transient with capped exponential backoff
and jitter, a readable `Retry-After` is
honoured, every other 4xx is permanent
and a 5xx is transient.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from datetime import UTC, datetime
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

ENDPOINT = "https://www.arbeitnow.com/api/job-board-api"
HOST = "www.arbeitnow.com"

#: How many postings the feed serves per page.
PER_PAGE = 100
#: How many times a 429 is retried before giving up.
MAX_RATE_LIMIT_RETRIES = 3
#: The backoff when a 429 carries no `Retry-After`.
DEFAULT_BACKOFF_SECONDS = 2.0
#: The default page cap. Each page is a request
#: against the board's bandwidth, so the loop
#: needs a ceiling no payload can argue with.
DEFAULT_MAX_PAGES = 3
#: The hard page cap, however high a caller sets it.
MAX_PAGES_CAP = 50

_Jitter = Callable[[], float]


class ArbeitnowSource:
    """The board-wide Arbeitnow job-board feed."""

    name = "arbeitnow"

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        max_pages: int = DEFAULT_MAX_PAGES,
        rate_limit_per_host_rps: float = 0.5,
        monotonic: Callable[[], float] = time.monotonic,
        sleeper: Sleeper = sleep,
        jitter: _Jitter = random.random,
    ) -> None:
        self._max_pages = max(1, min(max_pages, MAX_PAGES_CAP))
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

    async def search(self, query: JobQuery) -> list[RawJob]:
        """Postings from the feed, newest first.

        Pages are walked from the query's own
        page number until the query's limit is
        reached, a page comes back short, or
        the page cap is hit. The query's
        keywords and location are the
        application layer's to filter on, not
        this adapter's.
        """
        jobs: list[RawJob] = []
        for offset in range(self._max_pages):
            page = query.page + offset
            await self._limiter.acquire(HOST)
            response = await self._request(
                "GET",
                ENDPOINT,
                params={"page": page},
            )
            payload = _json(response)
            data = payload.get("data")
            if not isinstance(data, list):
                raise PermanentError(
                    "malformed Arbeitnow payload: data is not a list",
                    details={"page": page},
                )
            for entry in data:
                if not isinstance(entry, dict):
                    raise PermanentError(
                        "malformed Arbeitnow payload: a job is not an object",
                    )
                job = _job(entry)
                if job is not None:
                    jobs.append(job)
                    if len(jobs) >= query.limit:
                        return jobs
            if len(data) < PER_PAGE:
                # A short page is the feed's own
                # end-of-results signal: the next
                # page would be empty, and every
                # request is the board's bandwidth.
                break
        return jobs

    async def get_job(self, job_url: str) -> RawJob:
        """One posting by its URL, description included.

        The feed's pages carry every posting
        with its description, so the pages are
        walked — bounded by the page cap — and
        the posting matched by its own URL.
        """
        for offset in range(self._max_pages):
            page = 1 + offset
            await self._limiter.acquire(HOST)
            response = await self._request(
                "GET",
                ENDPOINT,
                params={"page": page},
            )
            payload = _json(response)
            data = payload.get("data")
            if not isinstance(data, list):
                raise PermanentError(
                    "malformed Arbeitnow payload: data is not a list",
                    details={"page": page},
                )
            for entry in data:
                if isinstance(entry, dict) and str(entry.get("url", "")) == job_url:
                    job = _job(entry)
                    if job is not None:
                        return job
            if len(data) < PER_PAGE:
                break
        raise PermanentError(
            "no Arbeitnow posting with that URL",
            details={"url": job_url},
        )

    async def supports_application(self) -> bool:
        """Arbeitnow is an aggregator: its postings apply on the
        employer's own page, whose flow this adapter does not drive."""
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

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        """One request, with a throttle handled the way Arbeitnow is.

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
                    f"Arbeitnow request failed: {exc}",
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
                    f"Arbeitnow returned {response.status_code}",
                    details={"url": url, "status": response.status_code},
                )
            if response.status_code >= 400:
                raise PermanentError(
                    f"Arbeitnow returned {response.status_code}",
                    details={"url": url, "status": response.status_code},
                )
            return response
        raise TransientError(
            "Arbeitnow rate limit did not clear",
            details={"url": url, "retries": MAX_RATE_LIMIT_RETRIES},
        )


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError as exc:
        raise PermanentError(
            "malformed Arbeitnow payload: not JSON",
            details={"url": str(response.url)},
        ) from exc
    if not isinstance(payload, dict):
        raise PermanentError(
            "malformed Arbeitnow payload: not an object",
            details={"url": str(response.url)},
        )
    return payload


def _job(entry: dict[str, Any]) -> RawJob | None:
    title = str(entry.get("title") or "").strip()
    url = _posting_url(entry.get("url"))
    if not title or url is None:
        # A posting without a title or a
        # vouchsafed URL is not one a
        # candidate could act on, so it is
        # dropped rather than emitted
        # half-formed.
        return None
    company_name = entry.get("company_name")
    remote = _remote(entry.get("remote"))
    location = str(entry.get("location") or "").strip()
    parts = [part for part in (location,) if part]
    if remote is True:
        parts.append("Remote")
    job_types = entry.get("job_types")
    tags = entry.get("tags")
    return RawJob(
        source="arbeitnow",
        external_id=str(entry.get("slug") or url),
        url=url,
        title=title,
        description_html=str(entry.get("description") or ""),
        # An absent employer name stays empty:
        # Arbeitnow is the board, not the
        # employer, and naming it as the
        # company would invent a fact.
        company_raw=(
            company_name.strip() if isinstance(company_name, str) and company_name.strip() else ""
        ),
        location_raw=", ".join(parts) or None,
        remote=remote,
        salary_raw=None,
        currency_raw=None,
        posted_at=_posted_at(entry.get("created_at")),
        employment_type=(
            str(job_types[0]).strip() if isinstance(job_types, list) and job_types else None
        ),
        tags=(
            tuple(str(tag) for tag in tags if isinstance(tag, str))
            if isinstance(tags, list)
            else ()
        ),
        raw=dict(entry),
    )


def _posting_url(value: Any) -> str | None:
    """The posting's URL, when the board vouches for it.

    Arbeitnow always serves postings on its own
    host, so an off-host or non-https URL is
    untrusted and the entry is dropped rather
    than emitted with a link this board did
    not vouch for.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = urlparse(value.strip())
    except ValueError:
        return None
    if parsed.scheme != "https" or parsed.hostname != HOST:
        return None
    return value.strip()


def _remote(value: Any) -> bool | None:
    """The posting's work model, as the feed states it.

    A missing `remote` stays unknown rather
    than reading as on-site, because the feed
    omits the field for postings it does not
    classify.
    """
    if isinstance(value, bool):
        return value
    return None


def _posted_at(value: Any) -> datetime | None:
    """The posting's creation time, in epoch seconds.

    A value that is not a number is an
    unknown date, not an error, because the
    date is optional enrichment.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(value, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None


__all__ = ["ArbeitnowSource"]
