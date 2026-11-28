"""SQL durable commands use the web API's existing browser owner and execution engine."""

from dataclasses import replace
from uuid import uuid4

import pytest
from tests.integration import test_applications_api as existing
from tests.integration.test_applications_api import (
    CANDIDATE_ANSWERS,
    Harness,
)

from app.config.settings import McpServerSettings
from app.domain.common.ids import ApplicationId
from app.domain.ports import OperationMode
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.routers import mcp_facade
from app.interfaces.mcp.browser_owner import ApiBrowserConsumer

pytestmark = [pytest.mark.integration, pytest.mark.api]


@pytest.fixture(scope="module")
def migrated_db(settings):
    yield from existing.migrated_db.__wrapped__(settings)


@pytest.fixture
def harness(settings, migrated_db, tmp_path, monkeypatch):
    yield from existing.harness.__wrapped__(settings, migrated_db, tmp_path, monkeypatch)


def _consumer(harness, extra_scopes=()):
    harness.app.state.settings.mcp_server = McpServerSettings(
        enabled=True,
        browser_enabled=True,
        scopes=["browser:write", "operations:read", "operations:cancel", *extra_scopes],
    )
    consumer = harness.client.portal.call(_build, harness.app)
    harness.app.dependency_overrides[mcp_facade.get_operation_store] = lambda: consumer.store
    harness.app.dependency_overrides[mcp_facade.get_uow] = lambda: SqlAlchemyUnitOfWork(
        engine=consumer.engine
    )
    return consumer


async def _build(app):
    return ApiBrowserConsumer(app)


def _call(harness, name, arguments):
    response = harness.client.post(f"/api/mcp/v1/tools/{name}", json={"arguments": arguments})
    assert response.status_code == 200, response.text
    return response.json()


def _command(harness, consumer, name, application):
    args = {"application_id": application, "idempotency_key": str(uuid4())}
    accepted = _call(harness, name, args)
    assert accepted["status"] == "accepted", accepted
    harness.client.portal.call(consumer.poll)
    polled = _call(harness, "get_operation", {"operation_id": accepted["operation_id"]})["data"]
    return polled, args


def test_managed_browser_resumes_same_fill_only_session_and_never_submits(harness: Harness):
    prepared = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key=str(uuid4()))
    application = prepared["application_id"]
    assert (
        harness.client.put(
            f"/api/applications/{application}/answers", json={"answers": CANDIDATE_ANSWERS}
        ).status_code
        == 200
    )
    consumer = _consumer(harness)
    try:
        paused, _ = _command(harness, consumer, "pause_application", application)
        assert paused["state"] == "needs_user_action", paused
        assert "resume_token" not in str(paused)
        assert harness.opened[0].promoted == 1
        resumed, args = _command(harness, consumer, "resume_application", application)
        assert resumed["state"] == "ready_for_review", resumed
        assert len(harness.opened) == 1 and harness.adapter.submit_calls == 0
        assert resumed["result"]["submitted"] is False
        replay = _call(harness, "resume_application", args)
        assert replay["data"]["replayed"]
        assert replay["operation_id"] == resumed["operation_id"]
        cancelled = _call(harness, "cancel_operation", {"operation_id": resumed["operation_id"]})
        assert cancelled["data"]["stopped"] is False
        harness.client.portal.call(consumer.poll)
        stopped = _call(harness, "get_operation", {"operation_id": resumed["operation_id"]})["data"]
        assert stopped["state"] == "cancelled" and stopped["result"]["stopped"] is True
        assert harness.opened[0].closed and harness.adapter.submit_calls == 0
    finally:
        harness.client.portal.call(consumer.engine.dispose)


def test_managed_browser_refuses_widening_and_lost_sessions(harness: Harness):
    prepared = harness.prepare(mode=OperationMode.PREPARE_ONLY, idempotency_key=str(uuid4()))
    consumer = _consumer(harness)
    try:
        refused, _ = _command(harness, consumer, "fill_application", prepared["application_id"])
        assert (
            refused["state"] == "failed" and refused["result"]["error"]["code"] == "policy_blocked"
        )
        browsing = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key=str(uuid4()))
        application = ApplicationId(browsing["application_id"])
        harness.registry.remove(application)
        lost, _ = _command(harness, consumer, "resume_application", str(application))
        assert lost["state"] == "needs_user_action", lost
        assert len(harness.opened) == 1 and harness.adapter.submit_calls == 0
        foreign, _ = _command(harness, consumer, "fill_application", str(uuid4()))
        assert foreign["result"]["error"]["code"] == "not_found"
    finally:
        harness.client.portal.call(consumer.engine.dispose)


def test_mcp_drain_refuses_new_commands_but_finishes_accepted_work_and_keeps_web_access(harness):
    application = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key=str(uuid4()))[
        "application_id"
    ]
    assert (
        harness.client.put(
            f"/api/applications/{application}/answers", json={"answers": CANDIDATE_ANSWERS}
        ).status_code
        == 200
    )
    consumer = _consumer(harness)
    try:
        accepted = _call(
            harness,
            "fill_application",
            {"application_id": application, "idempotency_key": "before-drain"},
        )
        harness.app.state.settings.mcp_server.accept_new_commands = False
        denied = _call(
            harness,
            "fill_application",
            {"application_id": application, "idempotency_key": "after-drain"},
        )
        assert denied["error"]["code"] == "unavailable"
        harness.client.portal.call(consumer.poll)
        result = _call(harness, "get_operation", {"operation_id": accepted["operation_id"]})["data"]
        assert result["state"] == "ready_for_review", result
        harness.app.state.settings.mcp_server.enabled = False
        assert harness.client.get("/api/mcp/v1/tools").status_code == 404
        assert harness.client.get(f"/api/applications/{application}").status_code == 200
        assert harness.adapter.submit_calls == 0
    finally:
        harness.client.portal.call(consumer.engine.dispose)


def test_parallel_fill_commands_serialize_and_cancel_preserves_completed_fields(
    harness, monkeypatch
):
    import asyncio

    application = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key=str(uuid4()))[
        "application_id"
    ]
    assert (
        harness.client.put(
            f"/api/applications/{application}/answers", json={"answers": CANDIDATE_ANSWERS}
        ).status_code
        == 200
    )
    consumer = _consumer(harness)
    try:
        first = _call(
            harness, "fill_application", {"application_id": application, "idempotency_key": "one"}
        )
        second = _call(
            harness, "fill_application", {"application_id": application, "idempotency_key": "two"}
        )

        async def both():
            await asyncio.gather(consumer.poll(), consumer.poll())

        harness.client.portal.call(both)
        for accepted in (first, second):
            polled = _call(harness, "get_operation", {"operation_id": accepted["operation_id"]})[
                "data"
            ]
            assert polled["state"] == "ready_for_review", polled
        assert len(harness.adapter.filled) == 2 and len(harness.opened) == 1
        assert harness.adapter.submit_calls == 0
    finally:
        harness.client.portal.call(consumer.engine.dispose)


def test_cancellation_during_fill_is_acknowledged_only_after_session_closes(harness, monkeypatch):
    from app.application.capabilities.operations import OperationService

    application = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key=str(uuid4()))[
        "application_id"
    ]
    assert (
        harness.client.put(
            f"/api/applications/{application}/answers", json={"answers": CANDIDATE_ANSWERS}
        ).status_code
        == 200
    )
    consumer = _consumer(harness)
    accepted = _call(
        harness,
        "fill_application",
        {"application_id": application, "idempotency_key": "cancel-during-fill"},
    )
    original_save = consumer.store.save
    lost_cleanup_writes = []

    async def save_with_one_cleanup_race(record, *, expected_revision):
        if (record.result or {}).get("stopped") and not lost_cleanup_writes:
            lost_cleanup_writes.append(record.id)
            current = await consumer.store.get(record.principal, record.id)
            await original_save(
                replace(current, result={**(current.result or {}), "concurrent_receipt": True}),
                expected_revision=current.revision,
            )
            return False
        return await original_save(record, expected_revision=expected_revision)

    monkeypatch.setattr(consumer.store, "save", save_with_one_cleanup_race)
    original = harness.adapter.fill_field

    async def fill_then_cancel(page, field, answer):
        await original(page, field, answer)
        await OperationService(consumer.store).cancel(
            str(harness.candidate), accepted["operation_id"]
        )

    monkeypatch.setattr(harness.adapter, "fill_field", fill_then_cancel)
    try:
        harness.client.portal.call(consumer.poll)
        polled = _call(harness, "get_operation", {"operation_id": accepted["operation_id"]})["data"]
        assert polled["state"] == "cancelled", polled
        assert polled["result"]["opened_browser"] is False
        assert lost_cleanup_writes and polled["result"]["concurrent_receipt"] is True
        assert len(harness.adapter.filled) == 1 and harness.opened[0].closed
        assert harness.adapter.submit_calls == 0
    finally:
        harness.client.portal.call(consumer.engine.dispose)


def test_another_execution_owner_requires_explicit_recovery_without_closing_its_browser(harness):
    application = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key=str(uuid4()))[
        "application_id"
    ]
    consumer = _consumer(harness)
    try:
        harness.client.portal.call(
            consumer.lease.acquire, application, str(harness.candidate), "other-worker"
        )
        polled, _ = _command(harness, consumer, "fill_application", application)
        assert polled["state"] == "needs_user_action", polled
        assert harness.adapter.filled == [] and harness.adapter.submit_calls == 0
        assert not harness.opened[0].closed
    finally:
        harness.client.portal.call(
            consumer.lease.release, application, str(harness.candidate), "other-worker"
        )
        harness.client.portal.call(consumer.engine.dispose)


def _enable_autopilot(harness, *, dry_run: bool, daily_cap: int | None = None):
    settings = harness.app.state.settings
    harness.app.state.settings = settings.model_copy(
        update={
            "autopilot": settings.autopilot.model_copy(
                update={"enabled": True, "dry_run": dry_run, "daily_cap": daily_cap}
            )
        }
    )


def _mcp_fill(harness, consumer, application):
    """Answer as the candidate and fill over MCP, so nothing submits on the way."""
    stored = harness.client.put(
        f"/api/applications/{application}/answers", json={"answers": CANDIDATE_ANSWERS}
    )
    assert stored.status_code == 200, stored.text
    polled, _ = _command(harness, consumer, "fill_application", application)
    assert polled["state"] == "ready_for_review", polled.get("result")


def _mcp_submit(harness, consumer, application, *, key):
    preview = _call(harness, "get_application_preview", {"application_id": application})
    assert preview["data"], preview["error"]
    token = preview["data"]["preview_token"]
    accepted = _call(
        harness,
        "submit_application",
        {
            "idempotency_key": key,
            "application_id": application,
            "confirm": True,
            "preview_token": token,
        },
    )
    assert accepted["status"] == "accepted", accepted
    harness.client.portal.call(consumer.poll)
    return _call(harness, "get_operation", {"operation_id": accepted["operation_id"]})["data"]


def test_mcp_submit_is_not_offered_and_never_clicks_with_autopilot_off(harness: Harness):
    application = harness.prepare(
        mode=OperationMode.REVIEW_AND_SUBMIT, idempotency_key=str(uuid4())
    )["application_id"]
    harness.fill_to_review(application)
    consumer = _consumer(harness, ("applications:read",))
    try:
        tools = {t["name"] for t in harness.client.get("/api/mcp/v1/tools").json()["tools"]}
        assert "submit_application" not in tools
        refused = harness.client.post(
            "/api/mcp/v1/tools/submit_application",
            json={
                "arguments": {
                    "idempotency_key": "off",
                    "application_id": application,
                    "confirm": True,
                    "preview_token": "x",
                }
            },
        )
        assert refused.json()["status"] != "accepted"
        assert harness.adapter.submit_calls == 0
    finally:
        harness.client.portal.call(consumer.engine.dispose)


def test_mcp_submit_clicks_once_with_autopilot_on_and_leaves_an_audit_receipt(harness: Harness):
    _enable_autopilot(harness, dry_run=False)
    application = harness.prepare(mode=OperationMode.AUTOPILOT, idempotency_key=str(uuid4()))[
        "application_id"
    ]
    consumer = _consumer(harness, ("applications:read",))
    try:
        _mcp_fill(harness, consumer, application)
        tools = {t["name"] for t in harness.client.get("/api/mcp/v1/tools").json()["tools"]}
        assert "submit_application" in tools
        done = _mcp_submit(harness, consumer, application, key="on")
        assert done["state"] == "succeeded", done.get("result")
        assert done["result"]["submitted"] is True and done["result"]["dry_run"] is False
        assert harness.adapter.submit_calls == 1
        fetched = harness.client.get(f"/api/applications/{application}")
        assert fetched.json()["status"] == "SUBMITTED"
        events = harness.client.portal.call(_receipts, harness, application)
        assert "submitted" in events
    finally:
        harness.client.portal.call(consumer.engine.dispose)


def test_mcp_submit_under_autopilot_dry_run_stops_before_the_click(harness: Harness):
    _enable_autopilot(harness, dry_run=True)
    application = harness.prepare(mode=OperationMode.AUTOPILOT, idempotency_key=str(uuid4()))[
        "application_id"
    ]
    consumer = _consumer(harness, ("applications:read",))
    try:
        _mcp_fill(harness, consumer, application)
        done = _mcp_submit(harness, consumer, application, key="dry")
        assert done["state"] == "succeeded", done.get("result")
        assert done["result"]["submitted"] is False and done["result"]["dry_run"] is True
        assert harness.adapter.submit_calls == 0
        events = harness.client.portal.call(_receipts, harness, application)
        assert "dry_run_completed" in events and "submitted" not in events
    finally:
        harness.client.portal.call(consumer.engine.dispose)


async def _receipts(harness, application):
    from sqlalchemy import select

    from app.infrastructure.db.engine import build_engine
    from app.infrastructure.db.models import AutopilotEvent

    engine = build_engine(harness.app.state.settings)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(
                select(AutopilotEvent.event).where(AutopilotEvent.application_id == application)
            )
            return [row[0] for row in rows]
    finally:
        await engine.dispose()


def test_mcp_submit_refuses_an_application_not_prepared_in_autopilot_mode(harness: Harness):
    _enable_autopilot(harness, dry_run=False)
    application = harness.prepare(
        mode=OperationMode.REVIEW_AND_SUBMIT, idempotency_key=str(uuid4())
    )["application_id"]
    consumer = _consumer(harness, ("applications:read",))
    try:
        _mcp_fill(harness, consumer, application)
        done = _mcp_submit(harness, consumer, application, key="manual")
        assert done["state"] == "failed", done
        assert done["result"]["error"]["code"] == "policy_blocked"
        assert harness.adapter.submit_calls == 0
        fetched = harness.client.get(f"/api/applications/{application}")
        assert fetched.json()["status"] != "SUBMITTED"
    finally:
        harness.client.portal.call(consumer.engine.dispose)


def test_mcp_submit_respects_the_autopilot_daily_cap(harness: Harness):
    _enable_autopilot(harness, dry_run=False, daily_cap=1)
    consumer = _consumer(harness, ("applications:read",))
    try:
        first = harness.prepare(mode=OperationMode.AUTOPILOT, idempotency_key=str(uuid4()))[
            "application_id"
        ]
        _mcp_fill(harness, consumer, first)
        assert _mcp_submit(harness, consumer, first, key="cap-1")["state"] == "succeeded"
        assert harness.adapter.submit_calls == 1
        assert harness.client.portal.call(_receipts, harness, first).count("submitted") == 1
        second = harness.prepare(mode=OperationMode.AUTOPILOT, idempotency_key=str(uuid4()))[
            "application_id"
        ]
        _mcp_fill(harness, consumer, second)
        refused = _mcp_submit(harness, consumer, second, key="cap-2")
        assert refused["state"] == "failed", refused.get("result")
        assert harness.adapter.submit_calls == 1
        assert "refused" in harness.client.portal.call(_receipts, harness, second)
    finally:
        harness.client.portal.call(consumer.engine.dispose)


def test_in_app_autopilot_submits_on_its_own_and_dry_run_does_not(harness: Harness):
    _enable_autopilot(harness, dry_run=True)
    dry = harness.prepare(mode=OperationMode.AUTOPILOT, idempotency_key=str(uuid4()))[
        "application_id"
    ]
    harness.fill_to_review(dry)
    assert harness.adapter.submit_calls == 0
    assert "dry_run_completed" in harness.client.portal.call(_receipts, harness, dry)

    _enable_autopilot(harness, dry_run=False)
    live = harness.prepare(mode=OperationMode.AUTOPILOT, idempotency_key=str(uuid4()))[
        "application_id"
    ]
    harness.fill_to_review(live)
    assert harness.adapter.submit_calls == 1
    assert harness.client.get(f"/api/applications/{live}").json()["status"] == "SUBMITTED"
    assert "submitted" in harness.client.portal.call(_receipts, harness, live)
