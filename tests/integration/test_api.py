"""API contract tests: error taxonomy, health, auth, trace id, SSE.

These run against the real application factory. The behaviours asserted here
are the ones a user depends on: a blocked action explains itself, an unknown
error never leaks a stack trace, and every response can be correlated to a log
line.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from app.config.settings import Settings
from app.domain.common.errors import (
    AuthenticationError,
    BlockedError,
    NeedsUserActionError,
    PermanentError,
    TransientError,
    UnknownError,
)
from app.domain.common.ids import DEFAULT_CANDIDATE_ID
from app.infrastructure.events.bus import InProcessEventBus
from app.interfaces.api.app import create_app
from app.interfaces.api.middleware.errors import STATUS_BY_ERROR
from app.interfaces.api.sse.stream import format_sse

pytestmark = [pytest.mark.integration, pytest.mark.api]


@pytest.fixture
def api(settings: Settings) -> TestClient:
    app = create_app(settings)
    with TestClient(app) as client:
        yield client


@pytest.fixture
def failing_app(settings: Settings) -> TestClient:
    """An app with one route per error class, to pin the mapping."""
    router = APIRouter()

    @router.get("/raise/{kind}")
    async def _raise(kind: str) -> None:
        if kind == "transient":
            raise TransientError("provider is down")
        if kind == "permanent":
            raise PermanentError("bad input")
        if kind == "needs_user":
            raise NeedsUserActionError("enter the OTP", prompt="Enter the code from your email")
        if kind == "blocked":
            raise BlockedError("robots.txt disallows this host", rule="robots_txt")
        if kind == "unknown":
            raise UnknownError("something odd")
        raise RuntimeError(f"boom: {kind}")

    app = create_app(settings)
    app.include_router(router)
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


# --- health ------------------------------------------------------------------


def test_health_is_200_and_minimal(api: TestClient) -> None:
    response = api.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["environment"] == "test"
    # A liveness probe must not leak configuration.
    assert "url" not in str(body).lower()


def test_readiness_reports_each_dependency(api: TestClient) -> None:
    response = api.get("/api/health/ready")
    # 200 when the hard dependencies answer, 503 otherwise. Both are valid; the
    # per-dependency breakdown is the contract.
    assert response.status_code in {200, 503}
    body = response.json()
    names = {d["name"] for d in body["dependencies"]}
    assert {"database", "redis", "llm_gateway"} <= names


def test_readiness_never_exposes_a_dsn_or_secret(api: TestClient) -> None:
    text = api.get("/api/health/ready").text.lower()
    for leak in ("password", "postgresql://", "sk-", "apikey"):
        assert leak not in text, f"readiness response leaked {leak!r}"


# --- error taxonomy ----------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "expected_status", "expected_code"),
    [
        ("transient", 503, "transient"),
        ("permanent", 422, "permanent"),
        ("needs_user", 409, "needs_user_action"),
        ("blocked", 403, "blocked"),
        ("unknown", 500, "unknown"),
    ],
)
def test_error_taxonomy_maps_to_the_right_status(
    failing_app: TestClient, kind: str, expected_status: int, expected_code: str
) -> None:
    response = failing_app.get(f"/raise/{kind}")
    assert response.status_code == expected_status
    body = response.json()
    assert body["code"] == expected_code
    assert body["status"] == expected_status
    assert body["type"].endswith(f"/{expected_code}")


def test_every_error_class_is_mapped(failing_app: TestClient) -> None:
    """A new error class must not silently fall through to a 200."""
    assert set(STATUS_BY_ERROR) >= {
        TransientError,
        PermanentError,
        NeedsUserActionError,
        BlockedError,
        UnknownError,
    }


def test_unknown_error_returns_no_stack_trace(failing_app: TestClient) -> None:
    response = failing_app.get("/raise/unexpected-thing")
    assert response.status_code == 500
    text = response.text
    assert "Traceback" not in text
    assert "boom:" not in text
    assert "RuntimeError" not in text
    assert response.json()["code"] == "internal_error"
    # But it must be correlatable.
    assert response.json().get("trace_id")


def test_blocked_error_carries_its_rule(failing_app: TestClient) -> None:
    """The UI explains a refusal with the rule id, not a generic message."""
    body = failing_app.get("/raise/blocked").json()
    assert body["rule"] == "robots_txt"


def test_needs_user_action_carries_a_prompt(failing_app: TestClient) -> None:
    body = failing_app.get("/raise/needs_user").json()
    assert body["prompt"] == "Enter the code from your email"


def test_domain_error_detail_is_safe_to_show(failing_app: TestClient) -> None:
    """Domain messages are authored by us, so they may be returned."""
    assert failing_app.get("/raise/needs_user").json()["detail"] == "enter the OTP"


# --- trace id ----------------------------------------------------------------


def test_every_response_carries_a_trace_id(api: TestClient) -> None:
    response = api.get("/api/health")
    assert response.headers.get("X-Trace-Id")


def test_incoming_trace_id_is_propagated(api: TestClient) -> None:
    response = api.get("/api/health", headers={"X-Trace-Id": "abc-123"})
    assert response.headers["X-Trace-Id"] == "abc-123"


def test_incoming_trace_id_is_sanitised(api: TestClient) -> None:
    """An unbounded header would be echoed into every log line and response."""
    response = api.get("/api/health", headers={"X-Trace-Id": "bad value\nwith\rnewline"})
    echoed = response.headers["X-Trace-Id"]
    assert "\n" not in echoed and "\r" not in echoed
    assert len(echoed) <= 64


def test_error_bodies_include_the_trace_id(failing_app: TestClient) -> None:
    response = failing_app.get("/raise/blocked", headers={"X-Trace-Id": "trace-me"})
    assert response.json()["trace_id"] == "trace-me"


# --- scaffold ----------------------------------------------------------------


def test_scaffold_routes_exist_and_return_501(api: TestClient) -> None:
    # `/api/applications` is deliberately absent: it now has a real router,
    # covered by test_applications_api.py. `/api/jobs` and
    # `/api/dashboard/summary` did the same, which test_jobs_api.py and
    # test_dashboard_api.py cover. `/api/answer-bank` and
    # `/api/answer-bank/{answer_id}` did too, with plan 27's router: its
    # GET/POST `/api/answer-bank`, PATCH/DELETE `/api/answer-bank/{answer_id}`
    # and the two `/api/answer-bank/triage` routes are served for real and
    # covered end to end in test_answer_bank_api.py. The profile router
    # serves `GET /api/profile/facts`; the `POST` it still declares as a
    # scaffold is below the path loop's reach, so the loop asserts the GET
    # scaffold the resumes prefix still carries.
    for path in ("/api/resumes/resume_id/versions",):
        response = api.get(path)
        assert response.status_code == 501, path
        body = response.json()
        # A stable, machine-readable body: the frontend compiles against it.
        assert body["code"] == "not_implemented"
        assert body["status"] == 501


def test_plan_06_endpoints_are_no_longer_scaffolds(api: TestClient) -> None:
    """A replaced scaffold must be gone, not shadowed by a later route."""
    spec = api.get("/openapi.json").json()
    scaffolds = {
        path: methods
        for path, methods in spec["paths"].items()
        if any("scaffold" in (tag or "") for tag in _tags_of(spec, path))
    }
    for path in (
        "/api/jobs",
        "/api/jobs/{job_id}",
        "/api/jobs/{job_id}/shortlist",
        "/api/search",
        "/api/discovery/runs",
        "/api/dashboard/summary",
        "/api/analytics/funnel",
        # Plan 27's answer-bank router replaced these, so they must be gone
        # from the scaffold set rather than merely outranked by it.
        "/api/answer-bank",
        "/api/answer-bank/{answer_id}",
    ):
        assert path not in scaffolds, f"{path} is still a 501 scaffold"


def _tags_of(spec: dict[str, Any], path: str) -> list[str]:
    tags: list[str] = []
    for operation in spec["paths"][path].values():
        tags.extend(operation.get("tags", []))
    return tags


def test_every_spec_endpoint_is_documented(api: TestClient) -> None:
    spec = api.get("/openapi.json").json()
    paths = set(spec["paths"])
    required = {
        "/api/profile",
        "/api/resumes",
        "/api/resumes/{resume_id}/versions",
        "/api/jobs",
        "/api/jobs/{job_id}",
        "/api/discovery/run",
        "/api/applications",
        "/api/applications/{application_id}",
        "/api/applications/{application_id}/answers",
        "/api/applications/{application_id}/submit",
        "/api/answer-bank",
        "/api/settings",
        "/api/dashboard/summary",
        "/api/analytics/funnel",
        "/api/events/stream",
        "/api/health",
        "/api/health/ready",
    }
    assert required <= paths, f"undocumented: {sorted(required - paths)}"


# --- metrics -----------------------------------------------------------------


def test_metrics_endpoint_exposes_the_funnel_counters(api: TestClient) -> None:
    response = api.get("/metrics")
    assert response.status_code == 200
    assert "text/plain" in response.headers["content-type"]
    body = response.text
    # Registered in Phase 1 so a dashboard can exist before the pipeline does.
    for metric in (
        "jobagent_jobs_discovered_total",
        "jobagent_applications_transitions_total",
        "jobagent_llm_calls_total",
        "jobagent_browser_failures_total",
        "jobagent_user_interventions_total",
    ):
        assert metric in body, f"missing metric {metric}"


# --- CORS --------------------------------------------------------------------


def test_cors_allows_the_dev_origin(api: TestClient) -> None:
    response = api.get("/api/health", headers={"Origin": "http://localhost:5173"})
    assert response.headers.get("access-control-allow-origin") == "http://localhost:5173"


def test_cors_does_not_allow_a_foreign_origin(api: TestClient) -> None:
    response = api.get("/api/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in response.headers


# --- SSE ---------------------------------------------------------------------


def test_sse_frame_format() -> None:
    frame = format_sse("application.status_changed", {"status": "SUBMITTED"}, event_id="t1")
    assert frame.startswith("id: t1\n")
    assert "event: application.status_changed\n" in frame
    assert frame.endswith("\n\n")
    assert '"status":"SUBMITTED"' in frame


def test_sse_frame_never_embeds_a_raw_newline_in_data() -> None:
    """A bare newline in `data:` ends the frame and would truncate it.

    JSON escapes newlines, so the payload stays on one line; the framing must
    hold for a payload that is not JSON-shaped.
    """
    frame = format_sse("x", {"note": "line1\nline2"})
    data_lines = [ln for ln in frame.splitlines() if ln.startswith("data: ")]
    assert len(data_lines) == 1
    # And it round-trips.
    assert json.loads(data_lines[0][len("data: ") :])["note"] == "line1\nline2"


class _FakeRequest:
    """A request that reports a disconnect after `disconnects_after` polls.

    Lets the stream generator terminate. An HTTP client cannot: `ASGITransport`
    buffers a streaming response until it completes, and the generator only
    completes on disconnect, so a client-level test would hang forever.
    """

    def __init__(self, disconnects_after: int = 3) -> None:
        self._remaining = disconnects_after

    async def is_disconnected(self) -> bool:
        if self._remaining <= 0:
            return True
        self._remaining -= 1
        await asyncio.sleep(0)
        return False


async def test_sse_stream_sends_retry_and_connected_frames(settings: Settings) -> None:
    from app.infrastructure.events.bus import InProcessEventBus
    from app.interfaces.api.sse.stream import event_stream

    frames: list[str] = []
    async for frame in event_stream(
        _FakeRequest(),
        bus=InProcessEventBus(),
        heartbeat_seconds=1,
        reconnect_ms=2000,
    ):
        frames.append(frame)
    assert frames[0] == "retry: 2000\n\n"
    assert "event: connected" in frames[1]
    assert str(DEFAULT_CANDIDATE_ID) in frames[1]


async def test_sse_stream_forwards_published_events(settings: Settings) -> None:
    """The end-to-end property: publish -> the stream renders a frame."""
    import asyncio

    from app.infrastructure.events.bus import EventName, InProcessEventBus, make_event
    from app.interfaces.api.sse.stream import event_stream

    bus = InProcessEventBus()

    async def publish_soon() -> None:
        await asyncio.sleep(0.01)
        await bus.publish(
            make_event(
                EventName.APPLICATION_SUBMITTED,
                candidate_id=DEFAULT_CANDIDATE_ID,
                application_id="app-1",
            )
        )

    publisher = asyncio.create_task(publish_soon())
    frames: list[str] = []
    async for frame in event_stream(
        _FakeRequest(disconnects_after=6),
        bus=bus,
        heartbeat_seconds=1,
        reconnect_ms=2000,
    ):
        frames.append(frame)
        if any("application.submitted" in f for f in frames):
            break
    await publisher
    submitted = [f for f in frames if "event: application.submitted" in f]
    assert submitted, f"no frame for the published event: {frames}"
    assert "app-1" in submitted[0]


async def test_sse_stream_heartbeats_when_idle() -> None:
    """An idle connection must stay open through intermediaries."""
    from app.infrastructure.events.bus import InProcessEventBus
    from app.interfaces.api.sse.stream import event_stream

    frames: list[str] = []
    async for frame in event_stream(
        _FakeRequest(disconnects_after=4),
        bus=InProcessEventBus(),
        heartbeat_seconds=1,
        reconnect_ms=1000,
    ):
        frames.append(frame)
        if frame.strip() == ": heartbeat":
            break
    assert any(f.strip() == ": heartbeat" for f in frames)


async def test_event_bus_delivers_to_a_subscriber() -> None:
    """publish -> receive, the property the SSE endpoint depends on."""
    bus = InProcessEventBus()
    received: list[Any] = []

    async def consume() -> None:
        async for event in bus.subscribe(candidate_id=DEFAULT_CANDIDATE_ID):
            received.append(event)
            if len(received) >= 1:
                return

    from app.infrastructure.events.bus import EventName, make_event

    task = __import__("asyncio").create_task(consume())
    await __import__("asyncio").sleep(0)
    await bus.publish(
        make_event(
            EventName.APPLICATION_SUBMITTED, candidate_id=DEFAULT_CANDIDATE_ID, application_id="a1"
        )
    )
    await __import__("asyncio").wait_for(task, timeout=2)
    assert received[0].name == EventName.APPLICATION_SUBMITTED


async def test_event_bus_filters_by_name() -> None:
    bus = InProcessEventBus()
    from app.infrastructure.events.bus import EventName, make_event

    async def consume() -> list[str]:
        names = []
        async for event in bus.subscribe(
            candidate_id=DEFAULT_CANDIDATE_ID, event_names=[EventName.JOB_SCORED]
        ):
            names.append(event.name)
            if len(names) >= 1:
                return names
        return names

    task = __import__("asyncio").create_task(consume())
    await __import__("asyncio").sleep(0)
    await bus.publish(make_event(EventName.JOB_DISCOVERED, candidate_id=DEFAULT_CANDIDATE_ID))
    await bus.publish(make_event(EventName.JOB_SCORED, candidate_id=DEFAULT_CANDIDATE_ID))
    names = await __import__("asyncio").wait_for(task, timeout=2)
    assert names == [EventName.JOB_SCORED]


# --- auth --------------------------------------------------------------------


def _protected_app(settings: Settings, **auth_kwargs: Any) -> FastAPI:
    from app.infrastructure.auth.local_single_user import LocalSingleUserAuth

    router = APIRouter()

    @router.get("/protected")
    async def _protected() -> dict[str, str]:
        return {"ok": "yes"}

    app = create_app(settings, auth_provider=LocalSingleUserAuth(**auth_kwargs))
    app.include_router(router)

    @app.get("/guarded")
    async def _guarded() -> dict[str, str]:
        from app.interfaces.api.app import get_principal

        principal = await get_principal(_request)  # type: ignore[name-defined]  # noqa: F821
        return {"candidate": str(principal.candidate_id)}

    return app


def test_no_token_configured_means_open_on_loopback(settings: Settings) -> None:
    from app.infrastructure.auth.local_single_user import LocalSingleUserAuth

    auth = LocalSingleUserAuth(api_token="", require_token=False)
    with TestClient(create_app(settings, auth_provider=auth)) as client:
        assert client.get("/api/health").status_code == 200


async def test_token_is_enforced_when_configured() -> None:
    from app.infrastructure.auth.local_single_user import LocalSingleUserAuth

    auth = LocalSingleUserAuth(api_token="s3cret")
    assert await auth.authenticate({"x-api-token": "s3cret"}) is not None


async def test_missing_token_is_rejected() -> None:
    from app.infrastructure.auth.local_single_user import LocalSingleUserAuth

    auth = LocalSingleUserAuth(api_token="s3cret")
    with pytest.raises(AuthenticationError) as refusal:
        await auth.authenticate({})

    assert refusal.value.code == "authentication_required"


async def test_wrong_token_is_rejected() -> None:
    from app.infrastructure.auth.local_single_user import LocalSingleUserAuth

    auth = LocalSingleUserAuth(api_token="s3cret")
    with pytest.raises(AuthenticationError) as refusal:
        await auth.authenticate({"x-api-token": "wrong"})

    assert refusal.value.code == "authentication_required"


async def test_configured_token_is_enforced_even_if_require_token_is_false() -> None:
    """Setting a token and leaving it inert would be a nasty surprise."""
    from app.infrastructure.auth.local_single_user import LocalSingleUserAuth

    auth = LocalSingleUserAuth(api_token="s3cret", require_token=False)
    assert auth.is_token_required is True


def test_auth_repr_never_leaks_the_token() -> None:
    from app.infrastructure.auth.local_single_user import LocalSingleUserAuth

    assert "s3cret" not in repr(LocalSingleUserAuth(api_token="s3cret"))
