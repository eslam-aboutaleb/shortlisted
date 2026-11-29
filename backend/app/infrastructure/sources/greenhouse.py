"""The Greenhouse boards adapter (spec §11, §24).

Greenhouse public boards need no authentication: the
board token is the whole credential. The adapter maps
the public boards API onto `RawJob` and nothing else —
filtering, scoring and dedup happen in the application
layer, so this adapter can never decide what the
candidate sees.

The retry policy lives in the shared `sources.client`
helpers, so this adapter and the SerpAPI one cannot
drift apart on how a throttle is handled: 429 is
transient with capped exponential backoff and jitter,
a readable `Retry-After` is honoured, every other 4xx
is permanent and a 5xx is transient.
"""

from __future__ import annotations

import html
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

BOARDS_API = "https://boards-api.greenhouse.io/v1/boards"
HOST = "boards-api.greenhouse.io"

#: How many times a 429 is retried before giving up.
MAX_RATE_LIMIT_RETRIES = 3
#: The backoff when a 429 carries no `Retry-After`.
DEFAULT_BACKOFF_SECONDS = 2.0

#: A Greenhouse job URL ends in the numeric job id.
_JOB_ID_PATTERN = re.compile(r"/jobs/(\d+)")

#: The board a hosted Greenhouse URL belongs to: boards.greenhouse.io/<board>/jobs/<id>.
_URL_BOARD_PATTERN = re.compile(r"greenhouse\.io/([^/?#]+)/jobs/\d+")

_Jitter = Callable[[], float]


class GreenhouseSource:
    """The public boards API of one Greenhouse board."""

    name = "greenhouse"

    def __init__(
        self,
        board_token: str,
        *,
        company: str = "",
        client: httpx.AsyncClient | None = None,
        rate_limit_per_host_rps: float = 0.5,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Sleeper = sleep,
        jitter: _Jitter = random.random,
    ) -> None:
        self._board_token = board_token
        self._company = company
        self._client = client
        self._owns_client = client is None
        self._limiter = RateLimiter(rate_limit_per_host_rps, clock=clock, sleeper=sleeper)
        self._sleeper = sleeper
        self._jitter = jitter

    @property
    def identity(self) -> str:
        """The board token: which board of this kind this adapter watches.

        `name` is the kind, and it is the port's identity — it is
        what `RawJob.source` carries and what dedup, persistence
        and the API read — so the board a registration is *about*
        lives here instead. Two boards are two registrations of
        one kind, never two kinds, and the token stays out of the
        domain data.
        """
        return self._board_token

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return bool(self._board_token)

    async def search(self, query: JobQuery) -> list[RawJob]:  # noqa: ARG002 - whole board
        """Every listing of the board, descriptions included (one request)."""
        await self._limiter.acquire(HOST)
        response = await self._request(
            "GET",
            f"{BOARDS_API}/{self._board_token}/jobs",
            params={"content": "true"},
        )
        payload = _json(response)
        listings = payload.get("jobs")
        if not isinstance(listings, list):
            raise PermanentError(
                "malformed Greenhouse board payload: jobs is not a list",
                details={"board": self._board_token},
            )
        return [_listing_job(entry, self._company) for entry in listings]

    async def get_job(self, job_url: str) -> RawJob:
        """The full posting, description included."""
        job_id = _job_id_from_url(job_url)
        # A hosted URL names its own board; asking this adapter's board about
        # another company's posting would report a live job as gone.
        hosted = _URL_BOARD_PATTERN.search(job_url)
        board = hosted.group(1) if hosted else self._board_token
        await self._limiter.acquire(HOST)
        response = await self._request("GET", f"{BOARDS_API}/{board}/jobs/{job_id}")
        return _detailed_job(_json(response), job_url, self._company)

    async def supports_application(self) -> bool:
        """Greenhouse apply URLs are supported (the Greenhouse adapter)."""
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
        """One request, with a throttle handled the way Greenhouse is.

        A 429 is retried a bounded number of times — the delay comes from
        the response's own `Retry-After`, or from a capped exponential
        with jitter when it states none — and a throttle that never clears
        is a `TransientError`: the caller's policy decides whether to try
        again, and this adapter never mistakes a pause for a fault.
        """
        for attempt in range(MAX_RATE_LIMIT_RETRIES):
            try:
                response = await self._http().request(method, url, params=params)
            except httpx.TransportError as exc:
                raise TransientError(
                    f"Greenhouse request failed: {exc}",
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
                    f"Greenhouse returned {response.status_code}",
                    details={"url": url, "status": response.status_code},
                )
            if response.status_code >= 400:
                raise PermanentError(
                    f"Greenhouse returned {response.status_code}",
                    details={"url": url, "status": response.status_code},
                )
            return response
        raise TransientError(
            "Greenhouse rate limit did not clear",
            details={"url": url, "retries": MAX_RATE_LIMIT_RETRIES},
        )


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError as exc:
        raise PermanentError(
            "malformed Greenhouse payload: not JSON",
            details={"url": str(response.url)},
        ) from exc
    if not isinstance(payload, dict):
        raise PermanentError(
            "malformed Greenhouse payload: not an object",
            details={"url": str(response.url)},
        )
    return payload


def _job_id_from_url(job_url: str) -> str:
    match = _JOB_ID_PATTERN.search(job_url)
    if match is None:
        raise PermanentError(
            "not a Greenhouse job URL: no numeric job id",
            details={"url": job_url},
        )
    return match.group(1)


def _listing_job(entry: Any, company: str) -> RawJob:
    if not isinstance(entry, dict):
        raise PermanentError(
            "malformed Greenhouse board payload: a listing is not an object",
        )
    location = entry.get("location")
    location_name = location.get("name") if isinstance(location, dict) else None
    return RawJob(
        source="greenhouse",
        external_id=str(entry.get("id", "")),
        url=str(entry.get("absolute_url", "")),
        title=str(entry.get("title", "")),
        description_html=_description(entry.get("content")),
        company_raw=company,
        location_raw=location_name,
        remote=_is_remote(location_name),
        posted_at=_datetime(entry.get("first_published") or entry.get("created_at")),
        tags=tuple(str(tag) for tag in entry.get("tags") or ()),
        raw=dict(entry),
    )


def _detailed_job(payload: dict[str, Any], job_url: str, company: str) -> RawJob:
    location = payload.get("location")
    location_name = location.get("name") if isinstance(location, dict) else None
    content = payload.get("content")
    return RawJob(
        source="greenhouse",
        external_id=str(payload.get("id", "")),
        url=job_url,
        title=str(payload.get("title", "")),
        description_html=_description(content),
        company_raw=company,
        location_raw=location_name,
        remote=_is_remote(location_name),
        posted_at=_datetime(payload.get("created_at")),
        tags=tuple(str(tag) for tag in payload.get("tags") or ()),
        raw=dict(payload),
    )


def _description(content: Any) -> str:
    """The posting body. The board API sends it HTML-escaped, so it is unescaped once."""
    return html.unescape(content) if isinstance(content, str) else ""


def _is_remote(location_name: str | None) -> bool | None:
    if location_name is None:
        return None
    return "remote" in location_name.lower()


def _datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


__all__ = ["GreenhouseSource"]
