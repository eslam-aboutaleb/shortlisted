"""The liveness probes, against a mocked HTTP layer.

No network: `httpx.MockTransport` serves every status the
probes react to, and the clock and sleeper are injected so
rate-limit pacing and 429 backoff are observable without
waiting real time.

The settings tests live here too: `tests/unit/infrastructure/
test_settings.py` does not exist in this repo, and the
liveness knobs are this feature's configuration surface.
"""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest
from pydantic import ValidationError

from app.config.settings import DiscoverySettings, Settings, load_settings
from app.domain.common.errors import BlockedError, PermanentError, TransientError
from app.infrastructure.sources.liveness import HttpLivenessProbe, SourceLivenessProbe

pytestmark = pytest.mark.unit

URL = "https://boards.example.com/acme/jobs/123"

LLM_MODELS = {
    "extraction": "test/extraction",
    "classification": "test/classification",
    "embeddings": "test/embeddings",
    "job_matching": "test/matching",
    "answer_generation": "test/answers",
    "validation": "test/validation",
}


class _FakeClock:
    """A clock that never moves, so pacing always delays."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class _Sleeper:
    """Records delays instead of sleeping."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


def _probe(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    sleeper: _Sleeper | None = None,
    jitter: Callable[[], float] | None = None,
) -> HttpLivenessProbe:
    options: dict[str, object] = {
        "client": httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        "clock": _FakeClock(),
        "sleeper": sleeper or _Sleeper(),
    }
    if jitter is not None:
        options["jitter"] = jitter
    return HttpLivenessProbe(**options)


class _FakeSource:
    """A `JobSource` whose `get_job` outcome is scripted per URL."""

    name = "fake"

    def __init__(self, outcome: Callable[[str], object]) -> None:
        self._outcome = outcome
        self.requested: list[str] = []

    async def get_job(self, job_url: str) -> object:
        self.requested.append(job_url)
        result = self._outcome(job_url)
        if isinstance(result, Exception):
            raise result
        return result


# ---------------------------------------------------------------------------
# HttpLivenessProbe: status verdicts
# ---------------------------------------------------------------------------


async def test_a_200_is_live() -> None:
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(200)

    probe = _probe(handler)
    assert await probe.is_live(URL) is True
    assert methods == ["HEAD"]


async def test_a_404_is_dead() -> None:
    probe = _probe(lambda request: httpx.Response(404))
    assert await probe.is_live(URL) is False


async def test_a_410_is_dead() -> None:
    probe = _probe(lambda request: httpx.Response(410))
    assert await probe.is_live(URL) is False


async def test_a_500_fails_open() -> None:
    probe = _probe(lambda request: httpx.Response(500))
    assert await probe.is_live(URL) is True


async def test_a_transport_error_fails_open() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    probe = _probe(handler)
    assert await probe.is_live(URL) is True


# ---------------------------------------------------------------------------
# HttpLivenessProbe: HEAD-then-GET fallback
# ---------------------------------------------------------------------------


async def test_head_falls_back_to_get_when_the_server_rejects_head() -> None:
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        if request.method == "HEAD":
            return httpx.Response(405)
        return httpx.Response(200)

    probe = _probe(handler)
    assert await probe.is_live(URL) is True
    assert methods == ["HEAD", "GET"]


async def test_the_get_fallback_still_reports_a_dead_posting() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "HEAD":
            return httpx.Response(405)
        return httpx.Response(410)

    probe = _probe(handler)
    assert await probe.is_live(URL) is False


# ---------------------------------------------------------------------------
# HttpLivenessProbe: pacing, backoff, timeout
# ---------------------------------------------------------------------------


async def test_requests_are_paced_per_host() -> None:
    sleeper = _Sleeper()
    probe = _probe(lambda request: httpx.Response(200), sleeper=sleeper)
    await probe.is_live(URL)
    await probe.is_live(URL)
    # The default 0.5 rps means 2s between requests to one host;
    # the first request is never paced, the second waits it out.
    assert sleeper.delays == [2.0]


async def test_pacing_is_per_host() -> None:
    sleeper = _Sleeper()
    probe = _probe(lambda request: httpx.Response(200), sleeper=sleeper)
    await probe.is_live(URL)
    await probe.is_live("https://other.example.com/jobs/9")
    assert sleeper.delays == []


async def test_a_throttle_is_retried_with_the_stated_delay() -> None:
    sleeper = _Sleeper()
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "1"})
        return httpx.Response(200)

    probe = _probe(handler, sleeper=sleeper)
    assert await probe.is_live(URL) is True
    assert len(calls) == 2
    assert sleeper.delays == [1.0]


async def test_a_throttle_that_never_clears_fails_open() -> None:
    sleeper = _Sleeper()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429)

    probe = _probe(handler, sleeper=sleeper, jitter=lambda: 0.0)
    assert await probe.is_live(URL) is True
    # One retry (the default `max_retries`), then fail-open.
    assert sleeper.delays == [1.0]


async def test_the_timeout_is_passed_to_the_client() -> None:
    probe = HttpLivenessProbe(timeout_seconds=2.5)
    built = probe._http()
    assert built.timeout == httpx.Timeout(2.5)
    await probe.close()


# ---------------------------------------------------------------------------
# HttpLivenessProbe: batches
# ---------------------------------------------------------------------------


async def test_is_live_batch_covers_every_url_with_mixed_verdicts() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/dead"):
            return httpx.Response(404)
        return httpx.Response(200)

    probe = _probe(handler)
    urls = [
        "https://boards.example.com/acme/jobs/live-one",
        "https://boards.example.com/acme/jobs/dead",
        "https://boards.example.com/acme/jobs/live-two",
    ]
    assert await probe.is_live_batch(urls) == {
        urls[0]: True,
        urls[1]: False,
        urls[2]: True,
    }


# ---------------------------------------------------------------------------
# SourceLivenessProbe
# ---------------------------------------------------------------------------


async def test_a_source_get_job_success_is_live() -> None:
    source = _FakeSource(lambda job_url: object())
    probe = SourceLivenessProbe(source)
    assert await probe.is_live(URL) is True
    assert source.requested == [URL]


async def test_a_permanent_error_is_dead() -> None:
    source = _FakeSource(lambda job_url: PermanentError("no such posting"))
    probe = SourceLivenessProbe(source)
    assert await probe.is_live(URL) is False


async def test_a_transient_error_fails_open() -> None:
    source = _FakeSource(lambda job_url: TransientError("blip"))
    probe = SourceLivenessProbe(source)
    assert await probe.is_live(URL) is True


async def test_a_blocked_error_fails_open() -> None:
    source = _FakeSource(lambda job_url: BlockedError("refused"))
    probe = SourceLivenessProbe(source)
    assert await probe.is_live(URL) is True


async def test_an_unexpected_error_fails_open() -> None:
    source = _FakeSource(lambda job_url: RuntimeError("surprise"))
    probe = SourceLivenessProbe(source)
    assert await probe.is_live(URL) is True


async def test_source_is_live_batch_covers_every_url_with_mixed_verdicts() -> None:
    def outcome(job_url: str) -> object:
        if job_url.endswith("/dead"):
            return PermanentError("no such posting")
        return object()

    source = _FakeSource(outcome)
    probe = SourceLivenessProbe(source)
    urls = [
        "https://boards.example.com/acme/jobs/live-one",
        "https://boards.example.com/acme/jobs/dead",
    ]
    assert await probe.is_live_batch(urls) == {urls[0]: True, urls[1]: False}
    assert source.requested == urls


# ---------------------------------------------------------------------------
# Liveness settings
# ---------------------------------------------------------------------------


def test_liveness_settings_defaults() -> None:
    discovery = DiscoverySettings()
    assert discovery.liveness_enabled is True
    assert discovery.liveness_timeout_seconds == 5.0
    assert discovery.liveness_max_retries == 1


def test_liveness_settings_defaults_on_the_root_settings(settings: Settings) -> None:
    assert settings.discovery.liveness_enabled is True
    assert settings.discovery.liveness_timeout_seconds == 5.0
    assert settings.discovery.liveness_max_retries == 1


def test_liveness_timeout_must_be_positive() -> None:
    with pytest.raises(ValidationError):
        DiscoverySettings(liveness_timeout_seconds=0)


@pytest.mark.parametrize("retries", [-1, 6])
def test_liveness_max_retries_is_bounded(retries: int) -> None:
    with pytest.raises(ValidationError):
        DiscoverySettings(liveness_max_retries=retries)


def test_liveness_settings_bind_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_DISCOVERY__LIVENESS_ENABLED", "false")
    monkeypatch.setenv("APP_DISCOVERY__LIVENESS_TIMEOUT_SECONDS", "2.5")
    monkeypatch.setenv("APP_DISCOVERY__LIVENESS_MAX_RETRIES", "3")
    loaded = load_settings(_env_file=None, llm={"models": LLM_MODELS})
    assert loaded.discovery.liveness_enabled is False
    assert loaded.discovery.liveness_timeout_seconds == 2.5
    assert loaded.discovery.liveness_max_retries == 3
