"""The authority an MCP operation needs when a worker picks it up.

An operation is queued under the authority of the moment; the worker checks it
again, so a feature switched off or a grant revoked after queuing stops the
work instead of running on stale permission.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.application.capabilities.external import ErrorCode, ToolError
from app.application.capabilities.grants import ClientGrant
from app.application.capabilities.operations import OperationRecord, OperationState
from app.config.settings import Settings
from app.workers.mcp_operations import _scope_configured, require_authority

pytestmark = pytest.mark.unit

NOW = datetime.now(UTC)
ISSUER = "https://issuer.example"
RESOURCE = "https://mcp.example"


def settings(**changes: Any) -> Settings:
    base = Settings()
    return base.model_copy(update={"mcp_server": base.mcp_server.model_copy(update=changes)})


def record(tool: str = "search_jobs", authority: dict[str, Any] | None = None) -> OperationRecord:
    arguments = {"_mcp_authority": authority} if authority is not None else {}
    return OperationRecord(
        id="op1",
        principal="owner",
        tool=tool,
        idempotency_key="k",
        input_hash="h",
        state=OperationState.RUNNING,
        created_at=NOW,
        updated_at=NOW,
        expires_at=NOW + timedelta(hours=1),
        arguments=arguments,
    )


class Grants:
    def __init__(self, grant: ClientGrant | None) -> None:
        self.grant = grant

    async def get(self, principal: str, grant_id: str) -> ClientGrant | None:
        return self.grant


def grant(**changes: Any) -> ClientGrant:
    values: dict[str, Any] = {
        "id": "g1",
        "candidate_id": "owner",
        "issuer": ISSUER,
        "subject": "s",
        "client_id": "c",
        "scopes": frozenset({"discovery:write"}),
        "expires_at": NOW + timedelta(hours=1),
    }
    return ClientGrant(**{**values, **changes})


def oauth(**changes: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "kind": "oauth",
        "grant_id": "g1",
        "token_expires_at": (NOW + timedelta(hours=1)).isoformat(),
        "resource": RESOURCE,
        "token_scopes": ["discovery:write"],
    }
    return {**values, **changes}


def hosted() -> Settings:
    return settings(hosted_enabled=True, oidc_issuer=ISSUER, oauth_resource=RESOURCE)


async def refused(rec: OperationRecord, config: Settings, grants: Any = None) -> ToolError:
    with pytest.raises(ToolError) as caught:
        await require_authority(rec, config, grants)
    return caught.value


async def test_a_local_operation_with_its_scope_configured_passes() -> None:
    await require_authority(record(), settings())


async def test_a_disabled_server_or_an_unknown_tool_is_blocked() -> None:
    assert (await refused(record(), settings(enabled=False))).code is ErrorCode.POLICY_BLOCKED
    assert (await refused(record("no_such_tool"), settings())).code is ErrorCode.POLICY_BLOCKED


async def test_discovery_preparation_and_browser_switches_each_block_their_tools() -> None:
    assert (
        await refused(record("search_jobs"), settings(discovery_enabled=False))
    ).code is ErrorCode.POLICY_BLOCKED
    blocked = await refused(record("rate_resume"), settings(preparation_enabled=False))
    assert blocked.code is ErrorCode.POLICY_BLOCKED
    assert "Preparation" in blocked.message
    browser = await refused(record("open_application"), settings(browser_enabled=False))
    assert "Browser" in browser.message


async def test_an_oauth_operation_needs_a_hosted_server_and_a_grant_store() -> None:
    rec = record(authority=oauth())

    assert (await refused(rec, settings(), Grants(grant()))).code is ErrorCode.FORBIDDEN
    assert (await refused(rec, hosted(), None)).code is ErrorCode.FORBIDDEN
    assert (await refused(record(authority={"kind": "other"}), hosted())).code is (
        ErrorCode.FORBIDDEN
    )


async def test_a_live_grant_for_this_resource_and_scope_passes() -> None:
    await require_authority(record(authority=oauth()), hosted(), Grants(grant()))


@pytest.mark.parametrize(
    ("grant_changes", "authority_changes"),
    [
        ({"revoked": True}, {}),
        ({"expires_at": NOW - timedelta(minutes=1)}, {}),
        ({"issuer": "https://other.example"}, {}),
        ({"scopes": frozenset({"jobs:read"})}, {}),
        ({}, {"resource": "https://elsewhere.example"}),
        ({}, {"token_scopes": ["jobs:read"]}),
        ({}, {"token_expires_at": (NOW - timedelta(minutes=1)).isoformat()}),
        ({}, {"token_expires_at": "not a date"}),
        ({}, {"token_expires_at": None}),
    ],
)
async def test_a_grant_that_expired_was_revoked_or_does_not_match_is_refused(
    grant_changes: dict[str, Any], authority_changes: dict[str, Any]
) -> None:
    rec = record(authority=oauth(**authority_changes))

    error = await refused(rec, hosted(), Grants(grant(**grant_changes)))

    assert error.code is ErrorCode.FORBIDDEN


async def test_a_missing_grant_is_refused() -> None:
    error = await refused(record(authority=oauth()), hosted(), Grants(None))

    assert error.code is ErrorCode.FORBIDDEN


def test_a_locked_off_scope_follows_autopilot_and_browser_write_rides_with_it() -> None:
    from app.infrastructure.db.runtime_options import LOCKED_OFF_SCOPES

    locked = next(iter(LOCKED_OFF_SCOPES))
    on = Settings().model_copy(
        update={"autopilot": Settings().autopilot.model_copy(update={"enabled": True})}
    )

    assert _scope_configured(locked, on)
    assert not _scope_configured(locked, Settings())
    assert _scope_configured("browser:write", on)
    assert _scope_configured("jobs:read", Settings())
    assert not _scope_configured("unknown:scope", Settings())


async def test_resume_rating_without_a_model_provider_says_so() -> None:
    from app.workers.mcp_operations import resume_handlers

    config = Settings(_env_file=None)
    assert not config.llm.api_key
    handlers = resume_handlers(config, lambda: None)

    with pytest.raises(ToolError) as caught:
        await handlers["rate_resume"](None)  # type: ignore[arg-type]

    assert caught.value.code is ErrorCode.UNAVAILABLE
    assert set(handlers) == {"rate_resume", "tailor_resume", "submit_tailoring"}


async def test_unreadable_dashboard_options_leave_the_settings_as_they_were() -> None:
    from app.workers.mcp_operations import _with_dashboard_options

    config = Settings()

    assert await _with_dashboard_options(config, object()) is config
