"""The source registry (spec §58): explicit plugin registration."""

from __future__ import annotations

import logging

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


class _BoardedSource(_FakeSource):
    """A `_FakeSource` that also says which board of its kind it watches.

    This is the shape `GreenhouseSource` has: one `name` for the
    kind, one `identity` per board.
    """

    def __init__(self, name: str, identity: str, *, configured: bool = True) -> None:
        super().__init__(name, configured=configured)
        self.identity = identity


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


# ---------------------------------------------------------------------------
# One name, many boards: `(name, identity)` is the key
# ---------------------------------------------------------------------------


async def test_two_identities_of_one_name_both_register() -> None:
    """N boards of one kind are N registrations, all of them kept.

    The kind alone cannot tell two boards apart, which is why the
    key is the pair: an operator who lists five boards registers
    five sources instead of silently discovering one.
    """
    registry = SourceRegistry()
    acme = _BoardedSource("greenhouse", "acme")
    beta = _BoardedSource("greenhouse", "beta")

    registry.register_job_source(acme)
    registry.register_job_source(beta)

    assert list(registry.job_sources()) == [acme, beta]
    assert registry.get_job_source("greenhouse", identity="acme") is acme
    assert registry.get_job_source("greenhouse", identity="beta") is beta


async def test_a_repeated_identity_is_rejected_and_the_first_survives() -> None:
    """One registration per board: the same pair twice is still a duplicate."""
    registry = SourceRegistry()
    first = _BoardedSource("greenhouse", "acme")
    other = _BoardedSource("greenhouse", "beta")

    registry.register_job_source(first)
    with pytest.raises(PermanentError) as excinfo:
        registry.register_job_source(_BoardedSource("greenhouse", "acme"))
    registry.register_job_source(other)

    assert list(registry.job_sources()) == [first, other]
    assert excinfo.value.details["name"] == "greenhouse"
    assert excinfo.value.details["identity"] == "acme"


async def test_a_name_lookup_answers_with_the_first_registration() -> None:
    """`get_job_source(name)` is the kind's own question, so it names one board.

    Several identities share a name, and a name can only answer
    with the first of them — the order the deployment listed them
    in. The docstring says so because the alternative, raising on
    an ambiguous name, would make a deployment with two boards
    unable to look up either.
    """
    registry = SourceRegistry()
    acme = _BoardedSource("greenhouse", "acme")
    beta = _BoardedSource("greenhouse", "beta")
    registry.register_job_source(acme)
    registry.register_job_source(beta)

    assert registry.get_job_source("greenhouse") is acme


async def test_a_board_is_looked_up_by_its_identity() -> None:
    registry = SourceRegistry()
    acme = _BoardedSource("greenhouse", "acme")
    beta = _BoardedSource("greenhouse", "beta")
    registry.register_job_source(acme)
    registry.register_job_source(beta)

    assert registry.get_job_source("greenhouse", identity="beta") is beta
    with pytest.raises(PermanentError):
        registry.get_job_source("greenhouse", identity="gamma")
    with pytest.raises(PermanentError):
        registry.get_job_source("adzuna", identity="beta")


async def test_a_caller_may_state_the_identity_itself() -> None:
    """A source that describes no identity is registered by its caller.

    `JobSource` declares `name` and nothing else, so which board an
    adapter watches is wiring: the caller that holds a source which
    cannot say so still gets one registration per board.
    """
    registry = SourceRegistry()
    acme = _FakeSource("greenhouse")
    beta = _FakeSource("greenhouse")

    registry.register_job_source(acme, identity="acme")
    registry.register_job_source(beta, identity="beta")

    assert list(registry.job_sources()) == [acme, beta]
    assert registry.get_job_source("greenhouse", identity="beta") is beta


async def test_a_source_that_describes_no_identity_registers_as_it_always_did() -> None:
    """The empty identity is the old one-slot-per-name behaviour, unchanged."""
    registry = SourceRegistry()
    alpha = _FakeSource("alpha")
    beta = _FakeSource("beta")

    registry.register_job_source(alpha)
    registry.register_job_source(beta)

    assert list(registry.job_sources()) == [alpha, beta]
    assert registry.get_job_source("alpha") is alpha
    assert registry.get_job_source("alpha", identity="") is alpha
    with pytest.raises(PermanentError):
        registry.register_job_source(_FakeSource("alpha"))
    assert await registry.configured_sources() == (alpha, beta)


async def test_unregister_removes_every_identity_of_a_name() -> None:
    """The port's identity is the name, so unregistering the kind takes its boards."""
    registry = SourceRegistry()
    acme = _BoardedSource("greenhouse", "acme")
    beta = _BoardedSource("greenhouse", "beta")
    other = _BoardedSource("lever", "acme")

    registry.register_job_source(acme)
    registry.register_job_source(beta)
    registry.register_job_source(other)
    registry.unregister_job_source("greenhouse")

    assert list(registry.job_sources()) == [other]
    with pytest.raises(PermanentError):
        registry.get_job_source("greenhouse")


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


async def test_a_duplicate_source_name_is_skipped_not_raised(
    settings: Settings,
) -> None:
    """A duplicate name must not stop the process from starting.

    `SourceRegistry` refuses it, which is right for a deliberate
    registration; the composition root registers what a deployment
    supplies, so one duplicate is logged and skipped instead.
    """
    first = _FakeSource("serpapi_google_jobs")
    second = _FakeSource("serpapi_google_jobs")

    registry = build_source_registry(settings, job_sources=(first, second))

    assert list(registry.job_sources()) == [first]


async def test_every_configured_board_registers_and_a_repeat_is_visible(
    settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Five boards configured is five sources registered, one skip if truly repeated.

    The defect this pins shut: `SourceRegistry` used to key on the
    name alone, so the second board of a kind was dropped and the
    operator was never told. Distinct identities must all register,
    and only a *repeated* identity is skipped — visibly, in the log.
    """
    acme = _BoardedSource("greenhouse", "acme")
    beta = _BoardedSource("greenhouse", "beta")
    gamma = _BoardedSource("greenhouse", "gamma")
    duplicate = _BoardedSource("greenhouse", "beta")

    with caplog.at_level(logging.WARNING, logger="app.infrastructure.composition"):
        registry = build_source_registry(
            settings, job_sources=(acme, beta, gamma, duplicate)
        )

    assert [source.identity for source in registry.job_sources()] == [
        "acme",
        "beta",
        "gamma",
    ]
    assert "already holds that name and identity" in caplog.text
    # The skip is logged against the kind and the mode — never the board token.
    assert getattr(caplog.records[-1], "source", None) == "greenhouse"
    assert getattr(caplog.records[-1], "mode", None) == "search"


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
    configured = _serpapi_settings(
        settings, serpapi_max_pages=2, rate_limit_per_host_rps=1_000
    )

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
