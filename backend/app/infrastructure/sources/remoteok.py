"""The Remote OK board-wide source.

Remote OK is a remote-jobs aggregator, not an ATS: its public API
(`https://remoteok.com/api`) serves one board-wide JSON array of remote
postings, with no tenant and no key. The adapter maps that array onto
`RawJob` and nothing else. Filtering, scoring and dedup stay in the
application layer.

Three properties of the feed shape this file:

* **Element 0 is not a posting.** The array opens with a legal notice
  object. It is skipped by shape (no `position`, no `url`), never by
  index, so a feed that drops the notice still parses.
* **The terms ask for attribution.** The notice says API users must link
  back to the posting on Remote OK and name Remote OK as the source. The
  adapter therefore keeps `url` as the Remote OK page (not the employer's
  `apply_url`, which is carried in `raw`), and stores the notice text in
  each posting's `raw["remoteok_terms"]` so a UI can render the credit.
  Failing to credit risks losing API access, so this is not decoration.
* **Salary is a USD range or nothing.** `salary_min` / `salary_max` are
  integers, `0` meaning undisclosed. A range is carried as text with the
  `$` (the feed names no currency code, so USD is an assumption of the
  symbol, not a fact the feed states); an undisclosed salary stays `None`.

Throttling follows the shared policy: 429 is retried a bounded number of
times honouring `Retry-After`, then surfaces as a `TransientError`; other
4xx is permanent and 5xx is transient. The adapter sends an identifying
`User-Agent`, as the feed's operators ask API clients to.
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
from app.infrastructure.sources.feed_cache import TtlCache

BASE_URL = "https://remoteok.com/api"
USER_AGENT = "shortlisted (self-hosted; remoteok attribution kept)"

#: How many times a 429 is retried before giving up.
MAX_RATE_LIMIT_RETRIES = 3
#: The backoff when a 429 carries no `Retry-After`.
DEFAULT_BACKOFF_SECONDS = 5.0

_Jitter = Callable[[], float]


class RemoteOkSource:
    """The board-wide Remote OK remote-jobs feed."""

    name = "remoteok"

    def __init__(
        self,
        *,
        base_url: str = BASE_URL,
        client: httpx.AsyncClient | None = None,
        rate_limit_per_host_rps: float = 0.2,
        monotonic: Callable[[], float] = time.monotonic,
        sleeper: Sleeper = sleep,
        jitter: _Jitter = random.random,
    ) -> None:
        self._endpoint = base_url.rstrip("/")
        self._client = client
        self._owns_client = client is None
        self._limiter = RateLimiter(rate_limit_per_host_rps, clock=monotonic, sleeper=sleeper)
        self._sleeper = sleeper
        self._jitter = jitter
        self._feed = TtlCache(monotonic)

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        """The feed is board-wide: it needs no tenant and no key."""
        return True

    async def search(self, query: JobQuery) -> list[RawJob]:  # noqa: ARG002 - the Protocol signature
        """Every remote posting on the feed, in one response."""
        return await self._fetch_all()

    async def get_job(self, job_url: str) -> RawJob:
        """One posting by its URL: the feed is re-read and matched.

        Remote OK writes its host in mixed case (`remoteOK.com`), so the
        match is case-insensitive on the whole URL.
        """
        wanted = job_url.strip().lower()
        for job in await self._fetch_all():
            if job.url.lower() == wanted:
                return job
        raise PermanentError("no Remote OK posting with that URL", details={"url": job_url})

    async def supports_application(self) -> bool:
        """Postings apply on the employer's own page, which this adapter does not drive."""
        return False

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _fetch_all(self) -> list[RawJob]:
        return list(await self._feed.get("feed", self._load_all))

    async def _load_all(self) -> list[RawJob]:
        await self._limiter.acquire(self._host())
        response = await self._request(self._endpoint)
        payload = _json(response)
        terms = _terms(payload)
        jobs: list[RawJob] = []
        for entry in payload:
            if not isinstance(entry, dict):
                raise PermanentError("malformed Remote OK payload: an entry is not an object")
            job = _job(entry, terms)
            if job is not None:
                jobs.append(job)
        return jobs

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = build_source_client()
            self._owns_client = True
        return self._client

    def _host(self) -> str:
        return urlparse(self._endpoint).hostname or "remoteok.com"

    async def _request(self, url: str) -> httpx.Response:
        for attempt in range(MAX_RATE_LIMIT_RETRIES):
            try:
                response = await self._http().request(
                    "GET", url, headers={"User-Agent": USER_AGENT}
                )
            except httpx.TransportError as exc:
                raise TransientError(
                    f"Remote OK request failed: {exc}", details={"url": url}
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
                    f"Remote OK returned {response.status_code}",
                    details={"url": url, "status": response.status_code},
                )
            if response.status_code >= 400:
                raise PermanentError(
                    f"Remote OK returned {response.status_code}",
                    details={"url": url, "status": response.status_code},
                )
            return response
        raise TransientError(
            "Remote OK rate limit did not clear",
            details={"url": url, "retries": MAX_RATE_LIMIT_RETRIES},
        )


def _json(response: httpx.Response) -> list[Any]:
    try:
        payload = response.json()
    except ValueError as exc:
        raise PermanentError(
            "malformed Remote OK payload: not JSON", details={"url": str(response.url)}
        ) from exc
    if not isinstance(payload, list):
        raise PermanentError(
            "malformed Remote OK payload: not an array", details={"url": str(response.url)}
        )
    return payload


def _terms(payload: list[Any]) -> str:
    """The legal notice, when the feed still opens with one."""
    for entry in payload:
        if isinstance(entry, dict) and isinstance(legal := entry.get("legal"), str):
            return legal
    return ""


def _salary(entry: dict[str, Any]) -> str | None:
    low, high = _amount(entry.get("salary_min")), _amount(entry.get("salary_max"))
    if low and high:
        return f"${low:,} - ${high:,}"
    if low or high:
        return f"${(low or high):,}"
    return None


def _amount(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int | float):
        return max(int(value), 0)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return 0


def _job(entry: dict[str, Any], terms: str) -> RawJob | None:
    title = str(entry.get("position") or "").strip()
    url = str(entry.get("url") or "").strip()
    if not title or not url:
        # The legal notice and any half-formed posting land here.
        return None
    tags = entry.get("tags")
    raw = dict(entry)
    if terms:
        raw["remoteok_terms"] = terms
    return RawJob(
        source="remoteok",
        external_id=str(entry.get("id") or entry.get("slug") or url),
        url=url,
        title=title,
        description_html=str(entry.get("description") or ""),
        company_raw=str(entry.get("company") or ""),
        location_raw=str(entry.get("location") or "").strip() or None,
        remote=True,
        salary_raw=_salary(entry),
        currency_raw=None,
        posted_at=_datetime(entry.get("date"), entry.get("epoch")),
        tags=(
            tuple(str(tag) for tag in tags if isinstance(tag, str))
            if isinstance(tags, list)
            else ()
        ),
        raw=raw,
    )


def _datetime(iso: Any, epoch: Any) -> datetime | None:
    if isinstance(iso, str) and iso:
        try:
            return datetime.fromisoformat(iso.replace("Z", "+00:00"))
        except ValueError:
            pass
    try:
        return datetime.fromtimestamp(int(epoch), tz=UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


__all__ = ["RemoteOkSource"]
