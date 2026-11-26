"""The Workable boards adapter (spec §11, §24).

Workable's public careers pages are a JavaScript app, so the
page HTML carries only a title. The same pages are backed by
a public JSON API that needs no authentication: the account
slug (the `gramian` in `apply.workable.com/gramian`) is the
whole credential. The adapter maps that API onto `RawJob` and
nothing else; filtering, scoring and dedup happen in the
application layer.

Two endpoints are used:

* `POST /api/v3/accounts/{account}/jobs` lists the board,
  paged by an opaque `nextPage` token. The listing carries no
  description, so a listed job has an empty `description_html`
  until `get_job` (or the enrichment worker) resolves it.
* `GET /api/v2/accounts/{account}/jobs/{shortcode}` returns
  one posting, description, requirements and benefits
  included.

Both URL forms a candidate meets resolve here:
`apply.workable.com/{account}/j/{shortcode}` and the short
`apply.workable.com/j/{shortcode}`. The short form names no
account, so `get_job` reads the account off the page itself
(its `subdomain` meta tag) before calling the JSON API; it
never assumes the source's own account owns the shortcode.

The retry policy is the shared one in `sources.client`: 429
is transient with capped backoff, a readable `Retry-After` is
honoured, every other 4xx is permanent and a 5xx is
transient.
"""

from __future__ import annotations

import html as html_lib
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

API = "https://apply.workable.com/api"
HOST = "apply.workable.com"

#: How many times a 429 is retried before giving up.
MAX_RATE_LIMIT_RETRIES = 3
#: The backoff when a 429 carries no `Retry-After`.
DEFAULT_BACKOFF_SECONDS = 2.0
#: A listing page holds 10 postings; this bounds one `search` call.
MAX_LISTING_PAGES = 10

_SUBDOMAIN_META = re.compile(
    r"""<meta\s+name=["']subdomain["']\s+content=["']([A-Za-z0-9-]+)["']""", re.IGNORECASE
)
_SHORTCODE = re.compile(r"^[0-9A-Za-z]{6,16}$")
_Jitter = Callable[[], float]


def parse_workable_url(job_url: str) -> tuple[str | None, str]:
    """`(account, shortcode)` from a Workable job URL.

    The account is `None` for the short `/j/{shortcode}` form.
    Anything that is not an `apply.workable.com` job URL is a
    `PermanentError`: the adapter never guesses.
    """
    parsed = urlparse(job_url)
    if (parsed.hostname or "").lower() != HOST:
        raise PermanentError("not a Workable job URL: wrong host", details={"url": job_url})
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) >= 2 and parts[-2] == "j" and _SHORTCODE.match(parts[-1]):
        account = parts[0] if len(parts) >= 3 else None
        return account, parts[-1]
    raise PermanentError("not a Workable job URL: no shortcode", details={"url": job_url})


class WorkableSource:
    """The public jobs API of one Workable account."""

    name = "workable"

    def __init__(
        self,
        account: str,
        *,
        client: httpx.AsyncClient | None = None,
        rate_limit_per_host_rps: float = 0.5,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Sleeper = sleep,
        jitter: _Jitter = random.random,
    ) -> None:
        self._account = account
        self._client = client
        self._owns_client = client is None
        self._limiter = RateLimiter(rate_limit_per_host_rps, clock=clock, sleeper=sleeper)
        self._sleeper = sleeper
        self._jitter = jitter

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return bool(self._account)

    async def search(self, query: JobQuery) -> list[RawJob]:
        """The account's published postings, without descriptions.

        The query is the application layer's to filter on. The
        listing is paged by token and bounded by the query's
        limit and `MAX_LISTING_PAGES`.
        """
        jobs: list[RawJob] = []
        token: str | None = None
        for _ in range(MAX_LISTING_PAGES):
            body: dict[str, Any] = {
                "query": "",
                "location": [],
                "department": [],
                "worktype": [],
                "remote": [],
            }
            if token:
                body["token"] = token
            await self._limiter.acquire(HOST)
            response = await self._request(
                "POST", f"{API}/v3/accounts/{self._account}/jobs", json=body
            )
            payload = _json(response)
            results = payload.get("results") if isinstance(payload, dict) else None
            if not isinstance(results, list):
                raise PermanentError(
                    "malformed Workable payload: no results array",
                    details={"url": str(response.url)},
                )
            jobs.extend(_listing_job(entry, self._account) for entry in results)
            token = payload.get("nextPage")
            if not token or not results or len(jobs) >= query.limit:
                break
        return jobs[: query.limit]

    async def get_job(self, job_url: str) -> RawJob:
        """The full posting, description included."""
        account, shortcode = parse_workable_url(job_url)
        if account is None:
            account = await self._account_of_short_url(job_url)
        await self._limiter.acquire(HOST)
        response = await self._request("GET", f"{API}/v2/accounts/{account}/jobs/{shortcode}")
        payload = _json(response)
        if not isinstance(payload, dict):
            raise PermanentError(
                "malformed Workable payload: not a posting object",
                details={"url": str(response.url)},
            )
        return _detailed_job(payload, account, job_url)

    async def _account_of_short_url(self, job_url: str) -> str:
        """The account a short `/j/{shortcode}` URL belongs to.

        The page is a JavaScript shell, but its head states the
        account in a `subdomain` meta tag. No tag is a
        `PermanentError`: the adapter does not fall back to its
        own account, which may not own the posting.
        """
        await self._limiter.acquire(HOST)
        response = await self._request("GET", job_url)
        match = _SUBDOMAIN_META.search(response.text)
        if match is None:
            raise PermanentError(
                "Workable page names no account",
                details={"url": job_url},
            )
        return match.group(1)

    async def supports_application(self) -> bool:
        """Workable postings carry their own application form."""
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
        json: dict[str, Any] | None = None,
    ) -> httpx.Response:
        for attempt in range(MAX_RATE_LIMIT_RETRIES):
            try:
                response = await self._http().request(method, url, json=json)
            except httpx.TransportError as exc:
                raise TransientError(
                    f"Workable request failed: {exc}", details={"url": url}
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
                    f"Workable returned {response.status_code}",
                    details={"url": url, "status": response.status_code},
                )
            if response.status_code >= 400:
                raise PermanentError(
                    f"Workable returned {response.status_code}",
                    details={"url": url, "status": response.status_code},
                )
            return response
        raise TransientError(
            "Workable rate limit did not clear",
            details={"url": url, "retries": MAX_RATE_LIMIT_RETRIES},
        )


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError as exc:
        raise PermanentError(
            "malformed Workable payload: not JSON",
            details={"url": str(response.url)},
        ) from exc


def _listing_job(entry: Any, account: str) -> RawJob:
    if not isinstance(entry, dict):
        raise PermanentError("malformed Workable payload: a posting is not an object")
    shortcode = str(entry.get("shortcode", ""))
    return _job(entry, account, f"https://{HOST}/{account}/j/{shortcode}", description="")


def _detailed_job(payload: dict[str, Any], account: str, job_url: str) -> RawJob:
    shortcode = str(payload.get("shortcode", ""))
    url = f"https://{HOST}/{account}/j/{shortcode}" if shortcode else job_url
    sections = [
        _section("", payload.get("description")),
        _section("Requirements", payload.get("requirements")),
        _section("Benefits", payload.get("benefits")),
    ]
    return _job(payload, account, url, description="\n".join(part for part in sections if part))


def _section(heading: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    return f"<h3>{heading}</h3>{value}" if heading else value


def _job(entry: dict[str, Any], account: str, url: str, *, description: str) -> RawJob:
    workplace = str(entry.get("workplace") or "")
    remote = entry.get("remote")
    is_remote = remote if isinstance(remote, bool) else (workplace == "remote" or None)
    return RawJob(
        source="workable",
        external_id=str(entry.get("shortcode", "")),
        url=url,
        title=html_lib.unescape(str(entry.get("title", ""))),
        description_html=description,
        company_raw=account,
        location_raw=_location(entry),
        remote=is_remote,
        posted_at=_datetime(entry.get("published")),
        employment_type=_text(entry.get("type")),
        tags=_tags(entry),
        raw=dict(entry),
    )


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _location(entry: dict[str, Any]) -> str | None:
    """Every country or city the posting lists, joined.

    A Workable posting can list several places (the Gramian one
    lists six countries), and a candidate's eligibility depends
    on the whole list, so none is dropped.
    """
    places = entry.get("locations")
    if not isinstance(places, list) or not places:
        places = [entry.get("location")]
    named: list[str] = []
    for place in places:
        if not isinstance(place, dict) or place.get("hidden"):
            continue
        label = ", ".join(str(place[key]).strip() for key in ("city", "country") if place.get(key))
        if label and label not in named:
            named.append(label)
    return "; ".join(named) or None


def _tags(entry: dict[str, Any]) -> tuple[str, ...]:
    tags: list[str] = []
    department = entry.get("department")
    if isinstance(department, list):
        tags.extend(str(item) for item in department if str(item).strip())
    for key in ("workplace", "type"):
        value = _text(entry.get(key))
        if value:
            tags.append(value)
    return tuple(tags)


def _datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


__all__ = ["WorkableSource", "parse_workable_url"]
