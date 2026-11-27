"""Dashboard options: feed and MCP scope switches stored in the settings table."""

from __future__ import annotations

import pytest

from app.config.settings import Settings
from app.infrastructure.db import runtime_options as options
from app.infrastructure.db.uow import InMemoryUnitOfWork

ROLES = (
    "extraction",
    "classification",
    "embeddings",
    "job_matching",
    "answer_generation",
    "validation",
    "tailoring",
)
MODELS = dict.fromkeys(ROLES, "test/x")


def _settings() -> Settings:
    return Settings(_env_file=None, llm={"models": MODELS})


async def test_changes_are_saved_and_read_back() -> None:
    async with InMemoryUnitOfWork() as uow:
        repo = uow.repositories.settings
        await options.save_changes(repo, feeds={"remoteok": False}, scopes={"jobs:read": False})
        await options.save_changes(repo, feeds={"remotive": False})
        saved = await options.load_overrides(repo)

    assert saved["feeds"] == {"remoteok": False, "remotive": False}
    assert saved["scopes"] == {"jobs:read": False}


async def test_feed_switches_reach_the_settings_the_worker_builds_sources_from() -> None:
    settings = _settings()
    assert options.effective_feeds(settings, {}) == {
        "remotive": True,
        "arbeitnow": True,
        "remoteok": True,
    }

    applied = options.apply_overrides(settings, {"feeds": {"arbeitnow": False}})

    assert applied.sources.arbeitnow.enabled is False
    assert applied.sources.remotive.enabled is True
    # the original is untouched
    assert settings.sources.arbeitnow.enabled is True


async def test_a_scope_switched_off_is_not_granted() -> None:
    configured = list(_settings().mcp_server.scopes)

    granted = options.effective_scopes(configured, {"scopes": {"discovery:write": False}})

    assert "discovery:write" not in granted
    assert "jobs:read" in granted


async def test_submit_can_never_be_switched_on() -> None:
    async with InMemoryUnitOfWork() as uow:
        with pytest.raises(options.OptionError):
            await options.save_changes(
                uow.repositories.settings, scopes={"applications:submit": True}
            )

    # even a hand-edited store cannot grant it
    granted = options.effective_scopes(
        ["jobs:read", "applications:submit"], {"scopes": {"applications:submit": True}}
    )
    assert granted == ["jobs:read"]


async def test_unknown_names_are_refused() -> None:
    async with InMemoryUnitOfWork() as uow:
        with pytest.raises(options.OptionError):
            await options.save_changes(uow.repositories.settings, feeds={"nope": True})
        with pytest.raises(options.OptionError):
            await options.save_changes(uow.repositories.settings, scopes={"nope:write": True})


def test_the_dashboard_document_lists_submit_as_locked_off() -> None:
    document = options.describe(_settings(), {"feeds": {"remoteok": False}})

    assert {item["name"]: item["enabled"] for item in document["feeds"]}["remoteok"] is False
    submit = [s for s in document["mcp"]["scopes"] if s["scope"] == "applications:submit"]
    assert submit == [{"scope": "applications:submit", "enabled": False, "locked": True}]
