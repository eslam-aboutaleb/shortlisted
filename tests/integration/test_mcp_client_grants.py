"""Real PostgreSQL explicit linking, cross-account refusal, expiry and revocation."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.application.capabilities.external import ToolError
from app.application.capabilities.grants import TokenIdentity
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.repositories.sql.mcp_grants import SqlGrantStore

pytestmark = pytest.mark.integration


async def test_explicit_link_cannot_be_taken_by_another_account_and_revocation_is_fresh(
    settings,
):
    engine = build_engine(settings)
    owner, other = str(uuid4()), str(uuid4())
    now = datetime.now(UTC)
    identity = TokenIdentity(
        "https://issuer.example",
        str(uuid4()),
        "sdk-client",
        frozenset({"jobs:read"}),
        now + timedelta(minutes=5),
    )
    store = SqlGrantStore(async_sessionmaker(engine, expire_on_commit=False))
    try:
        linked = await store.link(
            owner,
            identity,
            frozenset({"jobs:read", "resumes:write"}),
            now + timedelta(days=1),
        )
        assert linked.authorize(identity) == {"jobs:read"}
        with pytest.raises(ToolError, match="already linked"):
            await store.link(
                other, identity, frozenset({"jobs:read"}), now + timedelta(days=1)
            )
        assert await store.get(other, linked.id) is None
        assert not await store.revoke(other, linked.id)
        assert await store.revoke(owner, linked.id)
        fresh = await SqlGrantStore(store.sessions).for_identity(identity)
        with pytest.raises(ToolError, match="expired or revoked"):
            fresh.authorize(identity)
        # Explicit authenticated relinking can grant fresh consent, retaining ownership.
        renewed = await store.link(
            owner, identity, frozenset({"jobs:read"}), now + timedelta(days=1)
        )
        assert renewed.id == linked.id and renewed.authorize(identity) == {"jobs:read"}
        expired = TokenIdentity(
            identity.issuer,
            identity.subject,
            identity.client_id,
            identity.scopes,
            now - timedelta(seconds=1),
        )
        with pytest.raises(ToolError):
            renewed.authorize(expired)
    finally:
        await engine.dispose()


async def test_request_quota_is_atomic_across_store_instances(settings):
    import asyncio

    from app.infrastructure.db.repositories.sql.mcp_limits import SqlMcpLimits

    engine = build_engine(settings)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    candidate = str(uuid4())
    try:
        allowed = await asyncio.gather(
            *[SqlMcpLimits(sessions).consume(candidate, 5) for _ in range(20)]
        )
        assert sum(allowed) == 5
        assert await SqlMcpLimits(sessions).consume(str(uuid4()), 5)
    finally:
        await engine.dispose()


async def test_accepted_queue_limit_allows_replay_but_bounds_new_work(settings):
    from app.application.capabilities.operations import OperationService
    from app.infrastructure.db.repositories.sql.capability_operations import (
        SqlOperationStore,
    )

    engine = build_engine(settings)
    store = SqlOperationStore(
        async_sessionmaker(engine, expire_on_commit=False), max_active=2
    )
    service = OperationService(store)
    owner = str(uuid4())
    try:
        first, _ = await service.start(owner, "search_jobs", "first", {"query": "one"})
        await service.start(owner, "search_jobs", "second", {"query": "two"})
        replay, repeated = await service.start(
            owner, "search_jobs", "first", {"query": "one"}
        )
        assert repeated and replay.id == first.id
        with pytest.raises(ToolError, match="accepted-work limit"):
            await service.start(owner, "search_jobs", "third", {"query": "three"})
        await service.cancel(owner, first.id)
        await service.start(owner, "search_jobs", "third", {"query": "three"})
    finally:
        await engine.dispose()
