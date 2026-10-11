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
from app.domain.ports import JobSource
from app.infrastructure.composition import (
    build_arbeitnow_source,
    build_ashby_sources,
    build_bamboohr_sources,
    build_lever_sources,
    build_remotive_source,
    build_source_registry,
    build_teamtailor_sources,
)

pytestmark = pytest.mark.unit


def _handler(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={})


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(_handler))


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
