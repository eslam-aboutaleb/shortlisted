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
        "himalayas": True,
        "weworkremotely": True,
        "wuzzuf": True,
        "bayt": True,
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


async def test_submit_is_locked_off_while_autopilot_is_off() -> None:
    async with InMemoryUnitOfWork() as uow:
        with pytest.raises(options.OptionError, match="autopilot"):
            await options.save_changes(
                uow.repositories.settings, scopes={"applications:submit": True}
            )

    # even a hand-edited store cannot grant it
    granted = options.effective_scopes(
        ["jobs:read", "applications:submit"], {"scopes": {"applications:submit": True}}
    )
    assert granted == ["jobs:read"]
    assert "applications:submit" not in options.effective_scopes(
        list(_settings().mcp_server.scopes), {}
    )


async def test_submit_is_granted_only_while_autopilot_is_on() -> None:
    configured = list(_settings().mcp_server.scopes)

    on = options.effective_scopes(configured, {}, autopilot_enabled=True)
    off = options.effective_scopes(configured, {}, autopilot_enabled=False)

    assert "applications:submit" in on
    assert "applications:submit" not in off
    assert [s for s in on if s not in {"applications:submit", "browser:write"}] == off


async def test_autopilot_brings_the_browser_leg_it_needs_to_fill() -> None:
    configured = list(_settings().mcp_server.scopes)

    assert "browser:write" in options.effective_scopes(configured, {}, autopilot_enabled=True)
    assert "browser:write" not in options.effective_scopes(configured, {})
    assert "browser:write" not in options.effective_scopes(
        configured, {"scopes": {"browser:write": False}}, autopilot_enabled=True
    )


async def test_the_dashboard_can_still_switch_submit_off_under_autopilot() -> None:
    configured = list(_settings().mcp_server.scopes)
    async with InMemoryUnitOfWork() as uow:
        repo = uow.repositories.settings
        await options.save_changes(repo, scopes={"applications:submit": False})
        await options.save_changes(
            repo, scopes={"applications:submit": True}, autopilot_enabled=True
        )
        overrides = await options.load_overrides(repo)
        assert overrides["scopes"]["applications:submit"] is True

        await options.save_changes(repo, scopes={"applications:submit": False})
        overrides = await options.load_overrides(repo)

    granted = options.effective_scopes(configured, overrides, autopilot_enabled=True)
    assert "applications:submit" not in granted


async def test_the_dashboard_document_reports_submit_by_autopilot_state() -> None:
    def submit_row(autopilot: bool) -> dict:
        settings = Settings(
            _env_file=None, llm={"models": MODELS}, autopilot={"enabled": autopilot}
        )
        rows = options.describe(settings, {})["mcp"]["scopes"]
        return next(r for r in rows if r["scope"] == "applications:submit")

    assert submit_row(False) == {"scope": "applications:submit", "enabled": False, "locked": True}
    assert submit_row(True) == {"scope": "applications:submit", "enabled": True, "locked": False}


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
