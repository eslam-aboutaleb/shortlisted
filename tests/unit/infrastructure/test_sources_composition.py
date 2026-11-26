"""The composition root's source builders, against a
mocked API.

No network: `httpx.MockTransport` serves every
source, and the settings fixture supplies the
configuration the builders read.
"""

from __future__ import annotations

import httpx
import pytest

from app.config.settings import Settings
from app.domain.ports import JobQuery, JobSource
from app.infrastructure.composition import (
    build_arbeitnow_source,
    build_ashby_sources,
    build_bamboohr_sources,
    build_greenhouse_sources,
    build_lever_sources,
    build_remotive_source,
    build_source_registry,
    build_teamtailor_sources,
    build_workable_sources,
)

pytestmark = pytest.mark.unit

#: The model roles `LLMSettings` requires before any `Settings` can be built,
#: so a settings object under test needs nothing but the sources group.
MODEL_ROLES = {
    "extraction": "test/extraction",
    "classification": "test/classification",
    "embeddings": "test/embeddings",
    "job_matching": "test/matching",
    "answer_generation": "test/answers",
    "validation": "test/validation",
}


def _handler(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={})


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(_handler))


def _settings(**overrides: object) -> Settings:
    """Settings with no dotenv, so the environment is the only other input."""
    return Settings(_env_file=None, llm={"models": MODEL_ROLES}, **overrides)


async def test_build_greenhouse_sources_builds_one_per_board(
    settings: Settings,
) -> None:
    sources = build_greenhouse_sources(
        settings,
        boards=["acme", "beta"],
        client=_client(),
    )
    assert [source.name for source in sources] == ["greenhouse", "greenhouse"]
    assert all([await source.is_configured() for source in sources])


async def test_build_greenhouse_sources_drops_blank_and_repeated_boards(
    settings: Settings,
) -> None:
    """A blank token is no board, and a repeated one is still one board."""
    sources = build_greenhouse_sources(
        settings,
        boards=["acme", "  ", "", "acme"],
        client=_client(),
    )
    assert [source.name for source in sources] == ["greenhouse"]


async def test_build_greenhouse_sources_with_no_boards_builds_nothing(
    settings: Settings,
) -> None:
    assert build_greenhouse_sources(settings, boards=()) == ()
    assert build_greenhouse_sources(settings, boards=["", "   "]) == ()


async def test_the_greenhouse_boards_are_requested_in_the_order_given(
    settings: Settings,
) -> None:
    """The configured order is the search order, read back off the transport.

    A de-duplicated list would be indistinguishable from a dropped one if only
    the source count were asserted, so the board each source asks for is read
    from the request it makes: two boards, in the order given, no network.
    """
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        return httpx.Response(200, json={"content": []})

    sources = build_greenhouse_sources(
        settings,
        boards=["beta", "acme", "gamma", "beta"],
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    for source in sources:
        await source.search(JobQuery(keywords=("engineer",)))

    assert requested == [
        "/v1/boards/beta/jobs",
        "/v1/boards/acme/jobs",
        "/v1/boards/gamma/jobs",
    ]


def test_greenhouse_boards_watch_nothing_by_default() -> None:
    """The empty default: no company's board is invented for a deployment."""
    assert _settings().sources.greenhouse.boards == ()


def test_greenhouse_boards_accept_a_comma_separated_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The shape an operator types into an env file, blanks and repeats included."""
    monkeypatch.setenv("APP_SOURCES__GREENHOUSE__BOARDS", "beta, acme ,,beta")
    assert _settings().sources.greenhouse.boards == ("beta", "acme")


def test_greenhouse_boards_accept_a_json_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """The JSON shape every other list-valued key in `.env.example` uses."""
    monkeypatch.setenv("APP_SOURCES__GREENHOUSE__BOARDS", '["beta", "acme", "beta"]')
    assert _settings().sources.greenhouse.boards == ("beta", "acme")


async def test_the_configured_greenhouse_boards_register_through_the_allow_list(
    settings: Settings,
) -> None:
    """A deployment's list reaches the registry, so a search finds the boards."""
    configured = _settings(
        sources={"greenhouse": {"boards": ["acme"]}},
    )
    registry = build_source_registry(
        configured,
        job_sources=build_greenhouse_sources(
            configured,
            boards=configured.sources.greenhouse.boards,
            client=_client(),
        ),
    )

    assert [source.name for source in registry.job_sources()] == ["greenhouse"]


async def test_build_ashby_sources_builds_one_per_board(
    settings: Settings,
) -> None:
    sources = build_ashby_sources(
        settings,
        boards=["acme", "beta", "acme"],
        client=_client(),
    )
    assert [source.name for source in sources] == ["ashby", "ashby"]
    assert all([await source.is_configured() for source in sources])


async def test_build_ashby_sources_drops_blank_boards(
    settings: Settings,
) -> None:
    sources = build_ashby_sources(
        settings,
        boards=["acme", "  ", ""],
        client=_client(),
    )
    assert len(sources) == 1


async def test_build_ashby_sources_with_no_boards_builds_nothing(
    settings: Settings,
) -> None:
    assert build_ashby_sources(settings, boards=[]) == ()


async def test_build_lever_sources_builds_one_per_company(
    settings: Settings,
) -> None:
    sources = build_lever_sources(
        settings,
        companies=["acme", "beta"],
        client=_client(),
    )
    assert [source.name for source in sources] == ["lever", "lever"]


async def test_build_lever_sources_drops_blank_companies(
    settings: Settings,
) -> None:
    sources = build_lever_sources(
        settings,
        companies=["acme", "  ", ""],
        client=_client(),
    )
    assert len(sources) == 1


async def test_build_lever_sources_with_no_companies_builds_nothing(
    settings: Settings,
) -> None:
    assert build_lever_sources(settings, companies=()) == ()


async def test_a_lever_source_the_policy_refuses_is_skipped(
    settings: Settings,
) -> None:
    """Default-deny: a source the policy refuses is
    skipped, not raised on."""
    refused = settings.model_copy(
        update={
            "compliance": settings.compliance.model_copy(
                update={"allowed_sources": ("greenhouse",)}
            )
        }
    )
    sources = build_lever_sources(refused, companies=["acme"], client=_client())
    registry = build_source_registry(refused, job_sources=sources)

    assert list(registry.job_sources()) == []


async def test_build_bamboohr_sources_builds_one_per_tenant(
    settings: Settings,
) -> None:
    sources = build_bamboohr_sources(
        settings,
        tenants=["acme", "beta"],
        client=_client(),
    )
    assert [source.name for source in sources] == ["bamboohr", "bamboohr"]


async def test_build_bamboohr_sources_with_no_tenants_builds_nothing(
    settings: Settings,
) -> None:
    assert build_bamboohr_sources(settings, tenants=[]) == ()


async def test_build_teamtailor_sources_builds_one_per_board(
    settings: Settings,
) -> None:
    sources = build_teamtailor_sources(
        settings,
        boards=["acme", "beta"],
        client=_client(),
    )
    assert [source.name for source in sources] == ["teamtailor", "teamtailor"]


async def test_build_teamtailor_sources_with_no_boards_builds_nothing(
    settings: Settings,
) -> None:
    assert build_teamtailor_sources(settings, boards=[]) == ()


async def test_build_remotive_source_uses_the_configured_base_url(
    settings: Settings,
) -> None:
    configured = settings.model_copy(
        update={
            "sources": settings.sources.model_copy(
                update={
                    "remotive": settings.sources.remotive.model_copy(
                        update={"remotive_base_url": "https://mirror.example.com/api"}
                    )
                }
            )
        }
    )
    source = build_remotive_source(configured, client=_client())
    assert source.name == "remotive"
    assert await source.is_configured() is True


async def test_build_arbeitnow_source_builds_the_board_wide_feed(
    settings: Settings,
) -> None:
    source = build_arbeitnow_source(settings, client=_client())
    assert source.name == "arbeitnow"
    assert await source.is_configured() is True


async def test_the_new_sources_register_through_the_allow_list(
    settings: Settings,
) -> None:
    """The compliance allow-list names the six new
    sources, so a deployment that supplies them
    registers them rather than silently dropping
    them."""
    sources: tuple[JobSource, ...] = (
        *build_ashby_sources(settings, boards=["acme"], client=_client()),
        *build_lever_sources(settings, companies=["acme"], client=_client()),
        *build_bamboohr_sources(settings, tenants=["acme"], client=_client()),
        *build_teamtailor_sources(settings, boards=["acme"], client=_client()),
        build_remotive_source(settings, client=_client()),
        build_arbeitnow_source(settings, client=_client()),
    )

    registry = build_source_registry(settings, job_sources=sources)

    assert {source.name for source in registry.job_sources()} == {
        "ashby",
        "lever",
        "bamboohr",
        "teamtailor",
        "remotive",
        "arbeitnow",
    }


async def test_build_workable_sources_builds_one_per_account(
    settings: Settings,
) -> None:
    sources = build_workable_sources(settings, accounts=["gramian", " ", "gramian", "other"])

    assert [source.name for source in sources] == ["workable", "workable"]


async def test_build_workable_sources_with_no_accounts_builds_nothing(
    settings: Settings,
) -> None:
    assert build_workable_sources(settings, accounts=[]) == ()
