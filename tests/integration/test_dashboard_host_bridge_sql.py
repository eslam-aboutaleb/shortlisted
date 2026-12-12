"""The inbox persists intents, isolates owners and reuses the Codex session."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import delete

from app.infrastructure import host_bridge as bridge
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.models import DashboardHostEvent, DashboardHostSession
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork

pytestmark = pytest.mark.integration


async def test_durable_delivery_idempotency_failure_and_session_reuse(settings, monkeypatch):
    engine = build_engine(settings)

    def factory():
        return SqlAlchemyUnitOfWork(engine=engine)

    monkeypatch.setattr(bridge, "SqlAlchemyUnitOfWork", factory)
    owner = "bridge-" + uuid4().hex
    outsider = "bridge-other-" + uuid4().hex
    config = SimpleNamespace(timeout_seconds=30)
    sessions = []

    async def receive(config, session_id, prompt):
        sessions.append(session_id)
        assert "configuration_changed" in prompt or "search_requested" in prompt
        return "codex-test-session", "Acknowledged saved dashboard preferences."

    monkeypatch.setattr(bridge, "run_codex", receive)
    try:
        first = await bridge.enqueue(
            owner, "configuration_changed", "/api/settings", {}, "a", state="awaiting_result"
        )
        assert first == await bridge.enqueue(
            owner, "configuration_changed", "/api/settings", {}, "a"
        )
        assert not await bridge.dispatch_once(config)  # Not accepted yet.
        await bridge.finalize(first, 200)
        assert await bridge.dispatch_once(config)
        assert (await bridge.updates(owner))["events"][0]["state"] == "acknowledged"
        assert (await bridge.updates(outsider))["events"] == []
        await bridge.enqueue(owner, "search_requested", "/api/search", {}, "b")
        assert await bridge.dispatch_once(config)
        assert sessions == [None, "codex-test-session"]

        async def fail(*args):
            raise RuntimeError("host unavailable")

        monkeypatch.setattr(bridge, "run_codex", fail)
        await bridge.enqueue(
            owner, "configuration_changed", "/api/standing-facts/languages", {}, "c"
        )
        assert await bridge.dispatch_once(config)
        assert not await bridge.dispatch_once(config)  # No blind replay.
        assert (await bridge.updates(owner))["events"][0]["state"] == "failed"
        rejected = await bridge.enqueue(
            owner, "configuration_changed", "/api/settings", {}, "d", state="awaiting_result"
        )
        await bridge.finalize(rejected, 409)
        assert not await bridge.dispatch_once(config)
        assert (await bridge.updates(owner))["events"][0]["state"] == "rejected"

        async def interrupted(*args):
            import asyncio

            raise asyncio.CancelledError

        monkeypatch.setattr(bridge, "run_codex", interrupted)
        await bridge.enqueue(owner, "configuration_changed", "/api/settings", {}, "e")
        import asyncio

        with pytest.raises(asyncio.CancelledError):
            await bridge.dispatch_once(config)
        assert (await bridge.updates(owner))["events"][0]["state"] == "interrupted"
        assert not await bridge.dispatch_once(config)
    finally:
        async with factory() as uow:
            await uow.session.execute(
                delete(DashboardHostEvent).where(DashboardHostEvent.candidate_id == owner)
            )
            await uow.session.execute(
                delete(DashboardHostSession).where(DashboardHostSession.candidate_id == owner)
            )
            await uow.commit()
        await engine.dispose()
