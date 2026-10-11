"""Zero-token liveness probes.

A probe answers one question — is this posting still open? —
before the pipeline spends LLM evaluation budget on it. The
pattern is career-ops' `check-liveness.mjs`: a cheap public
check first, and only a definitive dead signal may discard a
posting.

Fail-open is the rule, and it is load-bearing. A false "dead"
is worse than the status quo: the candidate misses a real job.
So exactly two signals ever return `False` — an HTTP 404/410
from the generic probe, or the wrapped source adapter's
`PermanentError` ("no such posting"). Every uncertain outcome —
a network blip, a transient error, a throttle, an unexpected
status — returns `True`, and the posting proceeds to
evaluation.

Compliance: probes are zero-token public API only. No browser
automation, no LinkedIn, no auth-gated endpoints.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from urllib.parse import urlparse

import httpx

from app.domain.common.errors import PermanentError
from app.domain.ports import JobSource
from app.infrastructure.sources.client import (
    MAX_BACKOFF_SECONDS,
    RateLimiter,
    Sleeper,
    backoff_for_response,
    build_source_client,
    sleep,
)

#: Statuses that definitively mean the posting is gone.
DEAD_STATUSES: frozenset[int] = frozenset({404, 410})

#: Statuses that mean the server does not implement HEAD, so the
#: probe falls back to GET for a definitive answer.
_HEAD_UNSUPPORTED_STATUSES: frozenset[int] = frozenset({405, 501})

#: The backoff when a 429 carries no `Retry-After`.
DEFAULT_BACKOFF_SECONDS = 2.0

_Jitter = Callable[[], float]


class HttpLivenessProbe:
    """Generic probe: one HEAD against the posting URL.

    A HEAD is a byte-free ask, so a live posting costs almost
    nothing to confirm; servers that reject HEAD are asked with
    GET instead. The client, clock, sleeper and jitter are
    injected — the same collaborators every source adapter
    takes — so pacing and backoff are observable without
    waiting real time. The probe owns and closes its client
    only when it created it.
    """

    name = "http"

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Sleeper = sleep,
        jitter: _Jitter = random.random,
        timeout_seconds: float = 5.0,
        max_retries: int = 1,
        rate_limit_per_host_rps: float = 0.5,
    ) -> None:
        self._client = client
        self._owns_client = client is None
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._limiter = RateLimiter(rate_limit_per_host_rps, clock=clock, sleeper=sleeper)
        self._sleeper = sleeper
        self._jitter = jitter

    async def is_live(self, job_url: str) -> bool:
        """True unless the posting is definitively gone.

        Only a 404/410 is definitive. A throttle is retried a
        bounded number of times — the delay comes from the
        response's own `Retry-After`, or from a capped
        exponential with jitter when it states none — and a
        throttle that never clears, like a transport error,
        fails open: the posting stays in the pipeline.
        """
        host = urlparse(job_url).hostname or ""
        await self._limiter.acquire(host)
        for attempt in range(self._max_retries + 1):
            try:
                response = await self._request(job_url)
            except httpx.TransportError:
                # A network blip must never discard a real posting.
                return True
            if response.status_code == 429 and attempt < self._max_retries:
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
            return response.status_code not in DEAD_STATUSES
        # `max_retries` below zero would leave the loop empty;
        # failing open is the only safe answer.
        return True

    async def is_live_batch(self, job_urls: list[str]) -> dict[str, bool]:
        """Liveness for every URL, keyed by the URL itself."""
        return {url: await self.is_live(url) for url in job_urls}

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _request(self, job_url: str) -> httpx.Response:
        """One HEAD, falling back to GET when the server rejects HEAD."""
        response = await self._http().request("HEAD", job_url, timeout=self._timeout_seconds)
        if response.status_code in _HEAD_UNSUPPORTED_STATUSES:
            response = await self._http().request("GET", job_url, timeout=self._timeout_seconds)
        return response

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = build_source_client(timeout=self._timeout_seconds)
            self._owns_client = True
        return self._client


class SourceLivenessProbe:
    """Liveness through a source adapter's own `get_job`.

    The source adapters already know how to say "no such
    posting" — that is their `PermanentError` — so this wrapper
    reuses that knowledge instead of inventing a per-source
    probe class: one request to the source's canonical
    endpoint, classified by the adapter's own error taxonomy.
    A `TransientError`, a `BlockedError` or anything unexpected
    is uncertainty, and uncertainty fails open.
    """

    def __init__(self, source: JobSource) -> None:
        self._source = source

    @property
    def name(self) -> str:
        return self._source.name

    async def is_live(self, job_url: str) -> bool:
        """True unless the source definitively reports the posting gone."""
        try:
            await self._source.get_job(job_url)
        except PermanentError:
            # The adapter's definitive "no such posting" signal.
            return False
        except Exception:
            # TransientError, BlockedError, anything unexpected:
            # uncertainty, and uncertainty fails open.
            return True
        return True

    async def is_live_batch(self, job_urls: list[str]) -> dict[str, bool]:
        """Liveness for every URL, keyed by the URL itself."""
        return {url: await self.is_live(url) for url in job_urls}


__all__ = ["HttpLivenessProbe", "SourceLivenessProbe"]
