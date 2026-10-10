"""SerpAPI Google Jobs adapter.

This source uses SerpAPI's documented JSON endpoint rather
than fetching job board pages directly. Google Jobs may
return links hosted by LinkedIn, Indeed, and other boards;
those links are preserved as provenance, while the source
itself remains one authorized API integration and never
fetches those boards.

Three properties this adapter refuses to give up, because
each one was a real defect once:

* **Bounded requests.** A page that maps nothing stops the
  loop, and a hard page cap bounds it anyway. A provider
  page whose results all fail to map must never turn into
  an endless request loop against a metered endpoint.
* **Classified failures.** 429 is a throttle and is retried
  with backoff; every other 4xx is permanent and 5xx is
  transient. The caller's retry policy reads the class, so
  misreading a rate limit aborts a whole discovery cycle.
* **No credential in a URL.** The key travels in a header,
  the client never follows a redirect, and no link the
  provider hands back is ever fetched.
"""

from __future__ import annotations

import random
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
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

ENDPOINT = "https://serpapi.com/search.json"
HOST = "serpapi.com"
#: SerpAPI reads the key from this header, so it never appears in a URL
#: that a proxy, a redirect target or a log line could carry onward.
API_KEY_HEADER = "X-API-KEY"

#: Google Jobs returns ten results per page.
PAGE_SIZE = 10
#: A hard cap on the pages one query may pull. Each page is a billed
#: request, so the loop needs a ceiling that no payload can argue with.
MAX_PAGES = 5
#: How many times a 429 is retried before giving up.
MAX_RETRIES = 3
#: The backoff when a 429 carries no readable `Retry-After`.
DEFAULT_BACKOFF_SECONDS = 1.0
#: The default pacing for this host, requests per second.
DEFAULT_RATE_LIMIT_RPS = 0.5

_AGE_RE = re.compile(r"(?P<number>\d+)\+?\s*(?P<unit>hour|day|week|month)s?\s+ago", re.IGNORECASE)
_FRESH_AGE_RE = re.compile(r"just\s+posted|just\s+now|moments?\s+ago|today", re.IGNORECASE)

#: Where a disclosed salary can be read from. **None of these names is
#: verified against a live payload** — this repository's SerpAPI key is
#: empty — so the mapping is a lookup under every name in play, and a
#: missing extension yields `None` rather than a guess.
_SALARY_KEYS = ("salary", "salary_amount", "salary_range", "salary_raw", "salary_text")
_CURRENCY_KEYS = ("salary_currency", "salary_currency_code", "currency", "currency_raw")
#: A salary chip in the `extensions` list: "$120K - $150K a year".
_SALARY_CHIP_RE = re.compile(r"[$€£]\s*\d|\b(?:USD|EUR|GBP|EGP|SAR|AED)\b\s*\d")
#: Which extension key states whether a job is worked from home. The
#: provider reports it inside `detected_extensions`, so that container is
#: read first and the result itself second.
_REMOTE_KEY = "work_from_home"

_Jitter = Callable[[], float]


class SerpApiGoogleJobsSource:
    """Search Google Jobs through SerpAPI's official API endpoint."""

    name = "serpapi_google_jobs"

    def __init__(
        self,
        api_key: str,
        *,
        client: httpx.AsyncClient | None = None,
        clock: Callable[[], datetime] | None = None,
        max_pages: int = MAX_PAGES,
        rate_limit_per_host_rps: float = DEFAULT_RATE_LIMIT_RPS,
        monotonic: Callable[[], float] = time.monotonic,
        sleeper: Sleeper = sleep,
        jitter: _Jitter = random.random,
        retries: int = MAX_RETRIES,
        base_backoff_seconds: float = DEFAULT_BACKOFF_SECONDS,
    ) -> None:
        self._api_key = api_key
        self._client = client
        self._owns_client = client is None
        self._clock = clock or (lambda: datetime.now(UTC))
        self._max_pages = max(1, max_pages)
        self._limiter = RateLimiter(rate_limit_per_host_rps, clock=monotonic, sleeper=sleeper)
        self._sleeper = sleeper
        self._jitter = jitter
        self._retries = max(1, retries)
        self._base_backoff_seconds = base_backoff_seconds

    @property
    def requires_credentials(self) -> bool:
        return True

    async def is_configured(self) -> bool:
        return bool(self._api_key.strip())

    async def search(self, query: JobQuery) -> list[RawJob]:
        if not await self.is_configured():
            return []
        keywords = " ".join(query.keywords).strip()
        if not keywords:
            raise PermanentError("a Google Jobs query needs at least one keyword")
        params = self._base_params(query, keywords)
        jobs: list[RawJob] = []
        seen: set[str] = set()
        for page in range(self._max_pages):
            # `start` counts results, so it steps by the page size and not
            # by the caller's discovery limit: `num` says how many results
            # a page holds, and the two must move together or every page
            # after the first skips postings the caller never sees.
            start = (max(query.page - 1, 0) + page) * PAGE_SIZE
            await self._limiter.acquire(HOST)
            payload = await self._request({**params, "start": start})
            results = payload.get("jobs_results")
            if not isinstance(results, list):
                raise PermanentError(
                    "malformed SerpAPI Google Jobs payload: jobs_results is not a list"
                )
            mapped = len(jobs)
            for item in results:
                job = self._map_result(item, query.since)
                if job is None or job.url in seen:
                    continue
                seen.add(job.url)
                jobs.append(job)
                if len(jobs) >= query.limit:
                    break
            if len(jobs) >= query.limit:
                break
            if len(jobs) == mapped:
                # This page mapped nothing new: another page of the same
                # shape would not either, and every request is billed.
                break
            if len(results) < PAGE_SIZE:
                break
        return jobs

    async def get_job(self, job_url: str) -> RawJob:
        raise PermanentError(
            "SerpAPI Google Jobs is a search source; fetch a posting through "
            "its owning ATS or a pasted URL",
            details={"url": job_url},
        )

    async def supports_application(self) -> bool:
        return False

    async def close(self) -> None:
        """Close the client this source built, and leave an injected one alone.

        The client is the source's to close only when the source built it,
        so a composition root that shares one client is not surprised by a
        source closing it underneath another adapter.
        """
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            # Redirects are off: the key is a header now, and a redirect
            # would be a host the caller never named carrying it there.
            self._client = build_source_client(follow_redirects=False)
            self._owns_client = True
        return self._client

    @property
    def _api_headers(self) -> dict[str, str]:
        return {API_KEY_HEADER: self._api_key}

    def _base_params(self, query: JobQuery, keywords: str) -> dict[str, Any]:
        """The query-settable parameters, before pagination adds `start`.

        No credential belongs here: the key is a header, so a logged,
        proxied or redirected URL cannot carry it.
        """
        params: dict[str, Any] = {
            "engine": "google_jobs",
            "q": keywords,
            "num": PAGE_SIZE,
        }
        if query.location:
            params["location"] = query.location
        if query.since is not None and self._clock() - query.since <= timedelta(days=7):
            params["chips"] = "date_posted:past_week"
        return params

    async def _request(self, params: dict[str, Any]) -> dict[str, Any]:
        for attempt in range(self._retries):
            response = await self._send(params)
            if response.status_code != 429:
                return _payload(response)
            if attempt == self._retries - 1:
                break
            await self._sleeper(
                backoff_for_response(
                    response,
                    self._base_backoff_seconds,
                    attempt,
                    cap=MAX_BACKOFF_SECONDS,
                    rng=self._jitter,
                )
            )
        raise TransientError(
            "SerpAPI rate limit did not clear",
            details={"host": HOST, "retries": self._retries},
        )

    async def _send(self, params: dict[str, Any]) -> httpx.Response:
        try:
            return await self._http().get(ENDPOINT, params=params, headers=self._api_headers)
        except httpx.TransportError as exc:
            raise TransientError("SerpAPI request failed", details={"host": HOST}) from exc

    def _map_result(self, item: Any, since: datetime | None) -> RawJob | None:
        if not isinstance(item, dict):
            return None
        posted_at = _posted_at(item.get("detected_extensions"), now=self._clock())
        if posted_at is not None and since is not None and posted_at < since:
            return None
        url = _link(item)
        title = str(item.get("title") or "").strip()
        if not url or not title:
            return None
        salary, currency = _salary(item)
        return RawJob(
            source=self.name,
            external_id=str(item.get("job_id") or url),
            url=url,
            title=title,
            description_html=str(item.get("description") or ""),
            company_raw=str(item.get("company_name") or ""),
            location_raw=str(item.get("location") or "") or None,
            remote=_remote(item),
            salary_raw=salary,
            currency_raw=currency,
            posted_at=posted_at,
            employment_type=_employment_type(item.get("detected_extensions")),
            tags=tuple(str(value) for value in item.get("extensions") or () if value),
            raw={"provider": self.name, "result": item},
        )


def _payload(response: httpx.Response) -> dict[str, Any]:
    """The JSON body of a response, with its status classified.

    A 429 never reaches here: the retry loop owns it, so a throttle is
    always retried before it is ever reported.
    """
    if response.status_code >= 500:
        raise TransientError(
            f"SerpAPI returned {response.status_code}",
            details={"host": HOST, "status": response.status_code},
        )
    if response.status_code >= 400:
        raise PermanentError(
            f"SerpAPI returned {response.status_code}",
            details={"host": HOST, "status": response.status_code},
        )
    if response.status_code >= 300:
        raise PermanentError(
            "SerpAPI redirected the request; a redirect can carry the key "
            "to a host this source never named",
            details={"host": HOST, "status": response.status_code},
        )
    try:
        payload = response.json()
    except ValueError as exc:
        raise PermanentError("malformed SerpAPI response: not JSON") from exc
    if not isinstance(payload, dict):
        raise PermanentError("malformed SerpAPI response: expected an object")
    return payload


def _link(item: dict[str, Any]) -> str:
    """The posting's URL, for provenance and dedup.

    Google's own `share_link` is volatile and rotates between queries, so
    a provider-owned `link` is preferred and the apply options are the last
    resort. The URL is recorded, never fetched.
    """
    for key in ("job_apply_link", "link", "share_link"):
        value = item.get(key)
        if isinstance(value, str) and value.startswith(("http://", "https://")):
            return value
    apply_options = item.get("apply_options")
    if isinstance(apply_options, list):
        for option in apply_options:
            link = option.get("link") if isinstance(option, dict) else None
            if isinstance(link, str):
                return link
    return ""


def _remote(item: dict[str, Any]) -> bool | None:
    """Whether the posting is remote, when the provider states it.

    Absent stays `None` — unknown, not on-site — because a `False` here
    would let the location filter reject a posting that never said where
    it was worked from.
    """
    for container in (item.get("detected_extensions"), item):
        if not isinstance(container, dict):
            continue
        value = container.get(_REMOTE_KEY)
        if isinstance(value, bool):
            return value
    return None


def _salary(item: dict[str, Any]) -> tuple[str | None, str | None]:
    """The posting's disclosed salary, as text the parser can read.

    The structured extension is tried first, then the same keys one level
    up on the result, and finally a salary-looking chip in `extensions`
    — Google Jobs sometimes states the range there. Nothing found is
    `None`, never a figure invented from the description.
    """
    for container in (item.get("detected_extensions"), item):
        if not isinstance(container, dict):
            continue
        for key in _SALARY_KEYS:
            text = _text(container.get(key))
            if text is not None:
                return text, _currency(container)
    for chip in _chips(item.get("extensions")):
        if _SALARY_CHIP_RE.search(chip):
            return chip, None
    return None, None


def _currency(container: dict[str, Any]) -> str | None:
    for key in _CURRENCY_KEYS:
        text = _text(container.get(key))
        if text is not None:
            return text
    return None


def _text(value: Any) -> str | None:
    """A non-empty string, or `None`. Booleans are not text."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        return value.strip() or None
    return str(value)


def _chips(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(text for text in (_text(entry) for entry in value) if text is not None)


def _posted_at(extensions: Any, *, now: datetime) -> datetime | None:
    """When the posting went up, derived from Google's age label.

    "N units ago" is an exact offset back from `now`. "Just posted",
    "Today" and the like are the newest postings there are and resolve to
    `now`. Anything else stays `None`: an unreadable age is not a reason to
    throw a posting away, and never a reason to invent a date.
    """
    if not isinstance(extensions, dict):
        return None
    raw = extensions.get("posted_at")
    if not isinstance(raw, str) or not raw.strip():
        return None
    match = _AGE_RE.search(raw)
    if match is not None:
        number = int(match.group("number"))
        unit = match.group("unit").lower()
        days = number / 24 if unit == "hour" else number
        if unit == "week":
            days = number * 7
        if unit == "month":
            days = number * 30
        return now - timedelta(days=days)
    if _FRESH_AGE_RE.search(raw):
        return now
    return None


def _employment_type(extensions: Any) -> str | None:
    if not isinstance(extensions, dict):
        return None
    for key in ("schedule_type", "schedule"):
        value = _text(extensions.get(key))
        if value is not None:
            return value
    return None


__all__ = [
    "API_KEY_HEADER",
    "DEFAULT_BACKOFF_SECONDS",
    "DEFAULT_RATE_LIMIT_RPS",
    "ENDPOINT",
    "HOST",
    "MAX_BACKOFF_SECONDS",
    "MAX_PAGES",
    "MAX_RETRIES",
    "PAGE_SIZE",
    "SerpApiGoogleJobsSource",
]
