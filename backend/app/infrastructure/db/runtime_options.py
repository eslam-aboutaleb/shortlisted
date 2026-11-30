"""Options an operator changes in the dashboard, stored in the database.

Environment variables stay for secrets and infrastructure (database URL,
keys). Everything that is a plain on/off choice lives here instead: which free
job feeds are searched, and which MCP scopes the local agent connection holds.
The values sit in the existing `settings` table under one key, with no
candidate attached because this install serves a single candidate.

An override only narrows or flips what `Settings` already allows. The submit
scope is tied to the autopilot master switch (`APP_AUTOPILOT__ENABLED`): with
autopilot off, `applications:submit` is locked off and cannot be turned on
here; with it on, the scope is granted and the dashboard may switch it off.
"""

from __future__ import annotations

from typing import Any

from app.config.settings import McpServerSettings, Settings

OPTIONS_KEY = "runtime_options"
OPTIONS_OWNER = "system"

#: Free, keyless job feeds the dashboard can switch.
FEEDS: tuple[str, ...] = (
    "remotive",
    "arbeitnow",
    "remoteok",
    "himalayas",
    "weworkremotely",
    "wuzzuf",
    "bayt",
)

#: Scopes that are granted only while autopilot is enabled.
LOCKED_OFF_SCOPES: frozenset[str] = frozenset({"applications:submit"})

#: Every scope the dashboard lists: the default grant, then the locked one.
TOGGLEABLE_SCOPES: tuple[str, ...] = tuple(McpServerSettings().scopes)


class OptionError(ValueError):
    """The requested change is not one the dashboard may make."""


async def load_overrides(repo: Any) -> dict[str, Any]:
    """The saved overrides; `repo` is a settings repository (SQL or in-memory)."""
    return await repo.get_blob(OPTIONS_OWNER, OPTIONS_KEY) or {}


async def save_changes(
    repo: Any,
    *,
    feeds: dict[str, bool] | None = None,
    scopes: dict[str, bool] | None = None,
    autopilot_enabled: bool = False,
) -> dict[str, Any]:
    """Merge a partial change into the stored overrides and return the result."""
    for name in feeds or {}:
        if name not in FEEDS:
            raise OptionError(f"unknown job feed: {name}")
    for scope, on in (scopes or {}).items():
        if scope in LOCKED_OFF_SCOPES and on and not autopilot_enabled:
            raise OptionError(
                f"{scope} is locked off: it is granted only while autopilot is enabled "
                "(APP_AUTOPILOT__ENABLED=true)"
            )
        if scope not in TOGGLEABLE_SCOPES and scope not in LOCKED_OFF_SCOPES:
            raise OptionError(f"unknown scope: {scope}")
    value = await load_overrides(repo)
    value["feeds"] = {**value.get("feeds", {}), **(feeds or {})}
    value["scopes"] = {**value.get("scopes", {}), **(scopes or {})}
    await repo.put_blob(OPTIONS_OWNER, OPTIONS_KEY, value)
    return value


def effective_scopes(
    configured: list[str], overrides: dict[str, Any], *, autopilot_enabled: bool = False
) -> list[str]:
    """The configured scopes with the dashboard's switches applied.

    `applications:submit` is granted only while autopilot is enabled, and then
    unless the dashboard switched it off. With autopilot off it is never on.
    """
    switches: dict[str, bool] = overrides.get("scopes", {})
    granted = [
        scope
        for scope in configured
        if scope not in LOCKED_OFF_SCOPES and switches.get(scope, True)
    ]
    if autopilot_enabled:
        # The autopilot chain fills the form before it submits, so it needs the
        # browser leg too; without it the host can never reach a reviewable page.
        if "browser:write" not in granted and switches.get("browser:write", True):
            granted.append("browser:write")
        granted += [
            scope
            for scope in sorted(LOCKED_OFF_SCOPES)
            if switches.get(scope, True) and scope not in granted
        ]
    return granted


def effective_feeds(settings: Settings, overrides: dict[str, Any]) -> dict[str, bool]:
    switches: dict[str, bool] = overrides.get("feeds", {})
    return {
        name: bool(switches.get(name, getattr(settings.sources, name).enabled)) for name in FEEDS
    }


def apply_overrides(settings: Settings, overrides: dict[str, Any]) -> Settings:
    """A copy of `settings` with the dashboard's feed switches applied."""
    feeds = effective_feeds(settings, overrides)
    sources = settings.sources.model_copy(
        update={
            name: getattr(settings.sources, name).model_copy(update={"enabled": on})
            for name, on in feeds.items()
        }
    )
    return settings.model_copy(update={"sources": sources})


def describe(settings: Settings, overrides: dict[str, Any]) -> dict[str, Any]:
    """The dashboard document: each option, its state and whether it is locked."""
    switches: dict[str, bool] = overrides.get("scopes", {})
    configured = set(settings.mcp_server.scopes)
    autopilot = settings.autopilot.enabled
    return {
        "feeds": [
            {"name": name, "enabled": on}
            for name, on in effective_feeds(settings, overrides).items()
        ],
        "mcp": {
            "enabled": settings.mcp_server.enabled,
            "scopes": [
                {
                    "scope": scope,
                    "enabled": scope in configured and switches.get(scope, True),
                    "locked": False,
                }
                for scope in TOGGLEABLE_SCOPES
            ]
            + [
                {
                    "scope": scope,
                    "enabled": autopilot and switches.get(scope, True),
                    "locked": not autopilot,
                }
                for scope in sorted(LOCKED_OFF_SCOPES)
            ],
        },
    }
