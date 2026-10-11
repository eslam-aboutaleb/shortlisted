"""The BambooHR boards adapter.

BambooHR public boards need no authentication:
the tenant subdomain is the whole credential.
The adapter maps the public careers API onto
`RawJob` and nothing else — filtering, scoring
and dedup happen in the application layer, so
this adapter can never decide what the
candidate sees.

The list endpoint (`/careers/list`) returns
lightweight metadata — enough for a listing at
zero token cost — while the full posting lives
behind a second `/careers/<id>/detail` request,
which is exactly what `get_job` is for. The
list carries no publish date, so a listing's
`posted_at` is `None`: an absent date means
"unknown", never "stale", and nothing is
invented to fill it.

The tenant becomes a hostname, so it is
validated to a single DNS label at construction:
a tenant carrying dots or slashes would turn
`<tenant>.bamboohr.com` into a URL on another
host, which no amount of response parsing
could undo.

The retry policy lives in the shared
`sources.client` helpers, so this adapter and
the Greenhouse one cannot drift apart on how a
throttle is handled: 429 is transient with
capped exponential backoff and jitter, a
readable `Retry-After` is honoured, every other
4xx is permanent and a 5xx is transient.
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

#: A tenant is one DNS label: it becomes a hostname.
TENANT_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]*$")

#: How many times a 429 is retried before giving up.
MAX_RATE_LIMIT_RETRIES = 3
#: The backoff when a 429 carries no `Retry-After`.
DEFAULT_BACKOFF_SECONDS = 2.0

_Jitter = Callable[[], float]


class BambooHRSource:
    """The public careers API of one BambooHR tenant."""

    name = "bamboohr"

    def __init__(
        self,
        tenant: str,
        *,
        company: str = "",
        client: httpx.AsyncClient | None = None,
        rate_limit_per_host_rps: float = 0.5,
        monotonic: Callable[[], float] = time.monotonic,
        sleeper: Sleeper = sleep,
        jitter: _Jitter = random.random,
    ) -> None:
        tenant = tenant.strip().lower()
        if tenant and not TENANT_PATTERN.match(tenant):
            # The tenant is interpolated into the request
            # host, so a value that is not a single DNS
            # label would send the request — and any
            # future credential — to a host the
            # deployment never named. An empty tenant is
            # not invalid, merely unconfigured.
            raise PermanentError(
                "invalid BambooHR tenant: it must be a single DNS label",
                details={"tenant": tenant},
            )
        self._tenant = tenant
        self._company = company
        self._origin = f"https://{tenant}.bamboohr.com"
        self._client = client
        self._owns_client = client is None
        self._limiter = RateLimiter(rate_limit_per_host_rps, clock=monotonic, sleeper=sleeper)
        self._sleeper = sleeper
        self._jitter = jitter

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return bool(self._tenant)

    async def search(self, query: JobQuery) -> list[RawJob]:  # noqa: ARG002 - the Protocol signature
        """The tenant's open postings, metadata only.

        The list endpoint carries no description and
        no publish date; the application layer asks
        for a full posting through `get_job` when it
        needs either.
        """
        await self._limiter.acquire(self._tenant_host())
        response = await self._request("GET", f"{self._origin}/careers/list")
        payload = _json(response)
        rows = payload.get("result")
        if not isinstance(rows, list):
            raise PermanentError(
                "malformed BambooHR payload: result is not a list",
                details={"tenant": self._tenant},
            )
        jobs: list[RawJob] = []
        for row in rows:
            if not isinstance(row, dict):
                raise PermanentError(
                    "malformed BambooHR payload: a listing is not an object",
                )
            job_id = str(row.get("id", "")).strip()
            if not job_id or not str(row.get("jobOpeningName", "")):
                # A row without an id has no stable URL —
                # the URL is the dedup key — and a row
                # without a title is nothing a candidate
                # could act on.
                continue
            jobs.append(_listing_job(row, self._origin, self._company))
        return jobs

    async def get_job(self, job_url: str) -> RawJob:
        """One posting by its share URL, description included.

        The detail endpoint lives one path segment
        past the share URL, so the id is read from
        the URL the caller already holds and no
        separate identifier needs threading through.
        """
        job_id = _id_from_url(job_url)
        await self._limiter.acquire(self._tenant_host())
        response = await self._request(
            "GET",
            f"{self._origin}/careers/{job_id}/detail",
        )
        return _detailed_job(_json(response), job_url, self._company)

    async def supports_application(self) -> bool:
        """BambooHR boards carry their own application flow."""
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

    def _tenant_host(self) -> str:
        return f"{self._tenant}.bamboohr.com"

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        """One request, with a throttle handled the way BambooHR is.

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
                    f"BambooHR request failed: {exc}",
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
                    f"BambooHR returned {response.status_code}",
                    details={"url": url, "status": response.status_code},
                )
            if response.status_code >= 400:
                raise PermanentError(
                    f"BambooHR returned {response.status_code}",
                    details={"url": url, "status": response.status_code},
                )
            return response
        raise TransientError(
            "BambooHR rate limit did not clear",
            details={"url": url, "retries": MAX_RATE_LIMIT_RETRIES},
        )


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError as exc:
        raise PermanentError(
            "malformed BambooHR payload: not JSON",
            details={"url": str(response.url)},
        ) from exc
    if not isinstance(payload, dict):
        raise PermanentError(
            "malformed BambooHR payload: not an object",
            details={"url": str(response.url)},
        )
    return payload


def _id_from_url(job_url: str) -> str:
    """The posting id, which is the share URL's last segment."""
    segments = [segment for segment in urlparse(job_url).path.split("/") if segment]
    if not segments:
        raise PermanentError(
            "not a BambooHR job URL: no posting id",
            details={"url": job_url},
        )
    return segments[-1]


def _listing_job(row: dict[str, Any], origin: str, company: str) -> RawJob:
    job_id = str(row.get("id", "")).strip()
    location = row.get("location")
    city = location.get("city") if isinstance(location, dict) else None
    state = location.get("state") if isinstance(location, dict) else None
    parts = [part.strip() for part in (city, state) if isinstance(part, str) and part.strip()]
    is_remote = row.get("isRemote")
    # BambooHR sets `isRemote` to `1`/`true` when the
    # posting is remote and to `null` when it does not
    # say, so a missing value stays unknown rather than
    # reading as on-site.
    remote = bool(is_remote) if is_remote is not None else None
    if remote is True:
        parts.append("Remote")
    return RawJob(
        source="bamboohr",
        external_id=job_id,
        url=f"{origin}/careers/{job_id}",
        title=str(row.get("jobOpeningName", "")),
        description_html="",
        company_raw=company,
        location_raw=", ".join(parts) or None,
        remote=remote,
        posted_at=None,
        tags=(),
        raw=dict(row),
    )


def _detailed_job(
    payload: dict[str, Any],
    job_url: str,
    company: str,
) -> RawJob:
    result = payload.get("result")
    opening = result.get("jobOpening") if isinstance(result, dict) else None
    if not isinstance(opening, dict):
        raise PermanentError(
            "malformed BambooHR detail payload: result.jobOpening is not an object",
            details={"url": job_url},
        )
    job_id = _id_from_url(job_url)
    location = opening.get("location")
    employment_status = opening.get("employmentStatusLabel")
    description = opening.get("description")
    return RawJob(
        source="bamboohr",
        external_id=job_id,
        url=job_url,
        title=str(opening.get("jobOpeningName") or ""),
        description_html=description if isinstance(description, str) else "",
        company_raw=company,
        location_raw=location if isinstance(location, str) and location.strip() else None,
        remote=_optional_bool(opening.get("isRemote")),
        posted_at=_datetime(opening.get("datePosted")),
        employment_type=(
            employment_status.strip()
            if isinstance(employment_status, str) and employment_status.strip()
            else None
        ),
        tags=(),
        raw=dict(opening),
    )


def _optional_bool(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    return None


def _datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


__all__ = ["BambooHRSource"]
