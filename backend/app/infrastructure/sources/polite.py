"""Polite HTTP for sources that are not an ATS's own public API.

The board-wide feeds and the unofficial endpoints share one posture: an
honest user agent that names this product, a per-host pace, a capped retry
on a throttle, errors classified the way the rest of the source layer
classifies them, and `robots.txt` honoured wherever the site publishes one
we can read.

`robots.txt` is read once per host and kept for a day. A file that cannot be
read (no file, a server error, a transport failure) allows the request,
because there is nothing to honour; a file that can be read and forbids the
path raises `BlockedError`, so the source is skipped and the skip is
recorded instead of the request being sent anyway.
"""

from __future__ import annotations

import json
import random
import re
import time
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.domain.common.errors import BlockedError, PermanentError, TransientError
from app.infrastructure.sources.client import (
    MAX_BACKOFF_SECONDS,
    RateLimiter,
    Sleeper,
    backoff_for_response,
    build_source_client,
    sleep,
)
from app.infrastructure.sources.feed_cache import TtlCache

#: The product token a `User-agent:` group in a robots file can name.
PRODUCT_TOKEN = "shortlisted"  # noqa: S105 - a robots.txt agent name, not a secret
USER_AGENT = "shortlisted/1.0 (self-hosted personal job search; low volume, cached)"

#: How long a host's robots rules are kept.
ROBOTS_TTL_SECONDS = 24 * 60 * 60.0
#: How many times a 429 is retried before giving up.
MAX_RATE_LIMIT_RETRIES = 3
DEFAULT_BACKOFF_SECONDS = 5.0

_Jitter = Callable[[], float]


class RobotsRules:
    """The rules one robots file states for this product.

    Matching follows the Robots Exclusion Protocol: the group naming this
    product wins over `*`, the longest matching rule wins, `Allow` wins a
    tie, `*` matches any run of characters and a trailing `$` anchors the
    end. An empty `Disallow` allows everything.
    """

    def __init__(self, rules: list[tuple[bool, str]]) -> None:
        self._rules = [(allow, pattern, _compile(pattern)) for allow, pattern in rules if pattern]

    @classmethod
    def parse(cls, text: str, *, agent: str = PRODUCT_TOKEN) -> RobotsRules:
        groups: list[tuple[list[str], list[tuple[bool, str]]]] = []
        agents: list[str] = []
        rules: list[tuple[bool, str]] = []
        collecting_agents = False
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            field, _, value = line.partition(":")
            field, value = field.strip().lower(), value.strip()
            if field == "user-agent":
                if not collecting_agents:
                    agents, rules = [], []
                    groups.append((agents, rules))
                agents.append(value.lower())
                collecting_agents = True
            elif field in {"allow", "disallow"}:
                collecting_agents = False
                if groups:
                    rules.append((field == "allow", value))
            else:
                collecting_agents = False
        named = [r for names, r in groups if any(n != "*" and n in agent.lower() for n in names)]
        star = [r for names, r in groups if "*" in names]
        chosen = named or star
        return cls([rule for group in chosen for rule in group])

    def allows(self, path_and_query: str) -> bool:
        best: tuple[int, bool] | None = None
        for allow, pattern, regex in self._rules:
            if regex.match(path_and_query) is None:
                continue
            candidate = (len(pattern), allow)
            if (
                best is None
                or candidate[0] > best[0]
                or (candidate[0] == best[0] and allow and not best[1])
            ):
                best = candidate
        return True if best is None else best[1]


def _compile(pattern: str) -> re.Pattern[str]:
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    regex = ".*".join(re.escape(part) for part in body.split("*"))
    return re.compile(regex + ("$" if anchored else ""))


class PoliteClient:
    """One source's HTTP: honest agent, pacing, capped retry, robots."""

    def __init__(
        self,
        *,
        label: str,
        client: httpx.AsyncClient | None = None,
        rate_limit_per_host_rps: float = 0.5,
        monotonic: Callable[[], float] = time.monotonic,
        sleeper: Sleeper = sleep,
        jitter: _Jitter = random.random,
        respect_robots: bool = True,
    ) -> None:
        self._label = label
        self._client = client
        self._owns_client = client is None
        self._limiter = RateLimiter(rate_limit_per_host_rps, clock=monotonic, sleeper=sleeper)
        self._sleeper = sleeper
        self._jitter = jitter
        self._respect_robots = respect_robots
        self._robots = TtlCache(monotonic, ROBOTS_TTL_SECONDS)

    async def get(self, url: str, *, headers: Mapping[str, str] | None = None) -> httpx.Response:
        return await self._send("GET", url, headers=headers)

    async def post_json(
        self,
        url: str,
        body: Any,
        *,
        headers: Mapping[str, str] | None = None,
        content_type: str = "application/json",
    ) -> httpx.Response:
        """POST `body` as JSON under `content_type`, for APIs that insist on their own."""
        return await self._send(
            "POST",
            url,
            headers={"Content-Type": content_type, **(headers or {})},
            content=json.dumps(body).encode(),
        )

    async def ensure_allowed(self, url: str) -> None:
        """Raise `BlockedError` when a readable robots file forbids `url`."""
        if not self._respect_robots:
            return
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        rules: RobotsRules = await self._robots.get(origin, lambda: self._load_robots(origin))
        target = parts.path or "/"
        if parts.query:
            target = f"{target}?{parts.query}"
        if not rules.allows(target):
            raise BlockedError(
                f"{self._label}: robots.txt does not allow this request",
                rule="robots_txt",
                details={"url": url, "host": parts.netloc},
            )

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = build_source_client()
            self._owns_client = True
        return self._client

    async def _load_robots(self, origin: str) -> RobotsRules:
        try:
            response = await self._http().get(
                f"{origin}/robots.txt", headers={"User-Agent": USER_AGENT}
            )
        except httpx.HTTPError:
            return RobotsRules([])
        if response.status_code != 200:
            return RobotsRules([])
        return RobotsRules.parse(response.text)

    async def _send(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None,
        content: bytes | None = None,
    ) -> httpx.Response:
        await self.ensure_allowed(url)
        sent = {"User-Agent": USER_AGENT, **(headers or {})}
        host = urlsplit(url).hostname or ""
        for attempt in range(MAX_RATE_LIMIT_RETRIES):
            await self._limiter.acquire(host)
            try:
                response = await self._http().request(method, url, headers=sent, content=content)
            except httpx.TransportError as exc:
                raise TransientError(
                    f"{self._label} request failed: {exc}", details={"url": url}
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
                    f"{self._label} returned {response.status_code}",
                    details={"url": url, "status": response.status_code},
                )
            if response.status_code >= 400:
                raise PermanentError(
                    f"{self._label} returned {response.status_code}",
                    details={"url": url, "status": response.status_code},
                )
            return response
        raise TransientError(
            f"{self._label} rate limit did not clear",
            details={"url": url, "retries": MAX_RATE_LIMIT_RETRIES},
        )


def json_object(response: httpx.Response, *, label: str) -> dict[str, Any]:
    """The response body as a JSON object, or a `PermanentError` naming `label`."""
    try:
        payload = response.json()
    except ValueError as exc:
        raise PermanentError(
            f"malformed {label} payload: not JSON", details={"url": str(response.url)}
        ) from exc
    if not isinstance(payload, dict):
        raise PermanentError(
            f"malformed {label} payload: not an object", details={"url": str(response.url)}
        )
    return payload


__all__ = [
    "PRODUCT_TOKEN",
    "USER_AGENT",
    "PoliteClient",
    "RobotsRules",
    "json_object",
]
