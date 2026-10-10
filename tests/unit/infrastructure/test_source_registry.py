"""The source registry (spec §58): explicit plugin registration."""

from __future__ import annotations

import httpx
import pytest

from app.config.settings import Settings
from app.domain.common.errors import PermanentError
from app.domain.ports import JobQuery, RawJob
from app.infrastructure.composition import (
    build_serpapi_source,
    build_source_registry,
    close_sources,
)
from app.infrastructure.sources.registry import SourceRegistry
from app.infrastructure.sources.serpapi import SerpApiGoogleJobsSource

pytestmark = pytest.mark.unit


class _FakeSource:
    """A minimal JobSource stand-in."""

    def __init__(self, name: str, *, configured: bool = True) -> None:
        self.name = name
        self._configured = configured
        self.closed = False

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return self._configured

    async def search(self, query: JobQuery) -> list[RawJob]:
        return []

    async def get_job(self, job_url: str) -> RawJob:
        raise PermanentError("not implemented")

    async def supports_application(self) -> bool:
        return False

    async def close(self) -> None:
        self.closed = True


async def test_register_and_lookup_by_name() -> None:
    registry = SourceRegistry()
    source = _FakeSource("alpha")
    registry.register_job_source(source)
    assert registry.get_job_source("alpha") is source


async def test_a_duplicate_name_is_rejected() -> None:
    registry = SourceRegistry()
    registry.register_job_source(_FakeSource("alpha"))
    with pytest.raises(PermanentError):
        registry.register_job_source(_FakeSource("alpha"))


async def test_an_unknown_name_is_an_error() -> None:
    registry = SourceRegistry()
    with pytest.raises(PermanentError):
        registry.get_job_source("nope")


async def test_unregister_removes_the_source() -> None:
    registry = SourceRegistry()
    registry.register_job_source(_FakeSource("alpha"))
    registry.unregister_job_source("alpha")
    assert registry.job_sources() == ()
    with pytest.raises(PermanentError):
        registry.get_job_source("alpha")


async def test_listing_returns_every_registered_source() -> None:
    registry = SourceRegistry()
    alpha = _FakeSource("alpha")
    beta = _FakeSource("beta")
    registry.register_job_source(alpha)
    registry.register_job_source(beta)
    assert set(registry.job_sources()) == {alpha, beta}


async def test_listing_configured_sources_skips_the_unconfigured() -> None:
    registry = SourceRegistry()
    ready = _FakeSource("ready")
    idle = _FakeSource("idle", configured=False)
    registry.register_job_source(ready)
    registry.register_job_source(idle)
    assert await registry.configured_sources() == (ready,)


# ---------------------------------------------------------------------------
# The composition root's registration (spec §56, §58)
# ---------------------------------------------------------------------------


async def test_a_duplicate_source_name_is_skipped_not_raised(settings: Settings) -> None:
    """A duplicate name must not stop the process from starting.

    `SourceRegistry` refuses it, which is right for a deliberate
    registration; the composition root registers what a deployment
    supplies, so one duplicate is logged and skipped instead.
    """
    first = _FakeSource("serpapi_google_jobs")
    second = _FakeSource("serpapi_google_jobs")

    registry = build_source_registry(settings, job_sources=(first, second))

    assert list(registry.job_sources()) == [first]


async def test_a_refused_name_and_a_duplicate_do_not_stop_the_others(
    settings: Settings,
) -> None:
    """Both refusals in one go: the compliant source still registers."""
    refused = _FakeSource("adzuna")
    first = _FakeSource("serpapi_google_jobs")
    duplicate = _FakeSource("serpapi_google_jobs")

    registry = build_source_registry(settings, job_sources=(refused, first, duplicate))

    assert list(registry.job_sources()) == [first]


async def test_close_sources_closes_every_registered_source(settings: Settings) -> None:
    """No adapter's owned HTTP client outlives the process that built it."""
    first = _FakeSource("greenhouse")
    second = _FakeSource("generic")
    registry = build_source_registry(settings, job_sources=(first, second))

    await close_sources(registry)

    assert first.closed is True
    assert second.closed is True


async def test_close_sources_closes_an_owned_serpapi_client() -> None:
    """The SerpAPI adapter builds its own client when none is injected."""
    source = SerpApiGoogleJobsSource("test-key")
    registry = SourceRegistry()
    registry.register_job_source(source)
    built = source._http()

    await close_sources(registry)

    assert built.is_closed


async def test_close_sources_with_no_registry_is_a_noop() -> None:
    await close_sources(None)


# ---------------------------------------------------------------------------
# The SerpAPI source's budget (spec §3, §56)
# ---------------------------------------------------------------------------


def _serpapi_settings(settings: Settings, **discovery: object) -> Settings:
    """Settings with web search enabled and the SerpAPI key present."""
    return settings.model_copy(
        update={
            "discovery": settings.discovery.model_copy(
                update={
                    "web_search_enabled": True,
                    "serpapi_api_key": "test-key",
                    **discovery,
                }
            )
        }
    )


async def test_the_serpapi_source_is_off_unless_web_search_is_enabled(
    settings: Settings,
) -> None:
    """Default-off, per the locked decisions: an unconfigured web-search
    adapter silently no-ops rather than failing a discovery run."""
    assert settings.discovery.web_search_enabled is False
    assert build_serpapi_source(settings) is None


async def test_the_serpapi_source_needs_a_key(settings: Settings) -> None:
    enabled = _serpapi_settings(settings, serpapi_api_key="   ")

    assert build_serpapi_source(enabled) is None


async def test_the_serpapi_page_cap_comes_from_settings(settings: Settings) -> None:
    """The cap is budget, not preference: a deployment that pays per request
    can lower it without a code change."""
    configured = _serpapi_settings(settings, serpapi_max_pages=2, rate_limit_per_host_rps=1_000)

    async def handler(_: httpx.Request) -> httpx.Response:
        page = len(made)
        made.append(page)
        results = [
            {
                "job_id": f"{page}-{index}",
                "title": f"Role {page}-{index}",
                "company_name": "Example",
                "location": "Egypt",
                "link": f"https://jobs.example.test/{page}-{index}",
                "detected_extensions": {"posted_at": "1 day ago"},
            }
            for index in range(10)
        ]
        return httpx.Response(200, json={"jobs_results": results})

    made: list[int] = []
    source = build_serpapi_source(
        configured, client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    assert source is not None

    jobs = await source.search(JobQuery(("engineer",), limit=20))

    assert len(jobs) == 20
    assert len(made) == 2


async def test_the_serpapi_key_is_not_put_in_a_url(settings: Settings) -> None:
    """The factory hands the source a key, and the source puts it in a
    header."""
    configured = _serpapi_settings(settings)
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.url} {request.headers.get('x-api-key')}")
        return httpx.Response(200, json={"jobs_results": []})

    source = build_serpapi_source(
        configured, client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    assert source is not None

    await source.search(JobQuery(keywords=("engineer",)))

    assert seen[0].endswith("test-key")
    assert "api_key" not in seen[0]
