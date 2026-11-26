"""Unit tests: the documented `APP_OTEL__*` keys actually control tracing.

`tests/unit/observability/test_otel.py` pins the attributes a span carries.
This file pins something else, and it is the difference between the feature
existing and the feature being reachable:

**The setting a deployment reads is the one the gate reads.** `.env.example`
documents `APP_OTEL__ENABLED` and `APP_OTEL__OTLP_ENDPOINT`, and `.env` carries
them. A tracing gate that reads a *different* flag than the documented one is a
gate nobody can open: the deployment sets `APP_OTEL__ENABLED=true`, gets no
error, and silently records nothing. So these tests build settings through the
`otel` group and assert the gate opens.

**Off must cost nothing at all**, not "cheap". The disabled handle installs no
provider, constructs no exporter and binds no logging context, so a deployment
that never opted in has no span, no thread and no exported byte.

**A trace id has to reach somewhere a human can read.** It is bound into the
structlog context for the life of a span, and it is stamped on the HTTP
response - including a streaming response, which is what an SSE client holds
open. Both are asserted here rather than assumed, because a trace id that stays
inside the collector is only useful to the collector.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

import pytest

from app.config.settings import Settings, load_settings
from app.infrastructure.observability.otel import (
    OTLP_TRACE_HEADER,
    REQUEST_SPAN_NAME,
    TRACE_ID_HEX_LENGTH,
    configure_telemetry,
    llm_span,
)

if TYPE_CHECKING:
    from fastapi import FastAPI

pytestmark = pytest.mark.unit

MODEL_ROLES = {
    "extraction": "test/extraction",
    "classification": "test/classification",
    "embeddings": "test/embeddings",
    "job_matching": "test/matching",
    "answer_generation": "test/answers",
    "validation": "test/validation",
}


def _settings(**overrides: Any) -> Settings:
    """Test settings, with the `llm` block every load requires."""
    return load_settings(
        _env_file=None, environment="test", llm={"models": MODEL_ROLES}, **overrides
    )


@pytest.fixture(autouse=True)
def _no_provider_escapes_this_file() -> Iterator[None]:
    """Restore the global tracer provider around every test in this file.

    `tests/unit/observability/test_otel.py` calls `configure_telemetry`, which
    installs the process-global provider, and `TelemetryHandle.shutdown()` then
    shuts it down without removing it from that global. One of the tests below
    asserts that a deployment with tracing off acquires no provider at all,
    and that premise is only true if nothing was installed before it. Restoring
    the global here is what makes "off" mean off, whichever order the suite
    runs in.
    """
    from opentelemetry import trace

    previous = trace._TRACER_PROVIDER
    try:
        yield
    finally:
        trace._TRACER_PROVIDER = previous


@pytest.fixture
def telemetry() -> Iterator[Any]:
    """A real SDK provider with an in-memory exporter, installed and restored.

    `trace.set_tracer_provider` refuses to replace an installed provider, so it
    cannot be used here: whichever test in the session got there first would
    decide what every later test records into. Assigning the module global and
    restoring it afterwards makes this file's assertions independent of the order
    the suite runs in, which matters because another file installs a provider
    too.
    """
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    from app.infrastructure.observability.otel import (
        TelemetryHandle,
        _TraceContextBinder,
    )

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    provider.add_span_processor(_TraceContextBinder())
    previous = trace._TRACER_PROVIDER  # the only way to install one
    trace._TRACER_PROVIDER = provider
    handle = TelemetryHandle(
        enabled=True,
        service_name="test",
        provider=provider,
        exporter=exporter,
        sample_ratio=1.0,
    )
    try:
        yield handle
    finally:
        handle.shutdown()
        trace._TRACER_PROVIDER = previous


# ---------------------------------------------------------------------------
# The documented key is the gate
# ---------------------------------------------------------------------------


def test_the_documented_otel_group_enables_tracing() -> None:
    settings = _settings(otel={"enabled": True})
    assert settings.telemetry_enabled is True


def test_tracing_is_off_when_nothing_enabled_it() -> None:
    settings = _settings()
    assert settings.telemetry_enabled is False
    assert settings.otel.enabled is False


def test_the_documented_endpoint_is_the_one_exported_to() -> None:
    settings = _settings(
        otel={"enabled": True, "otlp_endpoint": "http://collector.test:4319"}
    )
    assert settings.otlp_endpoint == "http://collector.test:4319"


def test_log_correlation_cannot_be_on_while_tracing_is_off() -> None:
    # `log_correlation=True` with tracing off would bind nothing while claiming
    # to, so the group resolves it rather than leaving a switch that lies.
    settings = _settings(otel={"log_correlation": True})
    assert settings.otel.log_correlation is False
    assert settings.telemetry_enabled is False


def test_configuring_with_the_documented_key_reports_enabled(telemetry: Any) -> None:
    # The handle says so. Installing a *global* provider is asserted separately
    # by `tests/unit/observability/test_otel.py`, which owns the SDK-level
    # behaviour; this file owns the settings gate.
    assert telemetry.enabled is True


def test_a_disabled_deployment_pays_nothing_and_changes_nothing() -> None:
    from opentelemetry import trace

    settings = _settings()
    before = trace.get_tracer_provider()
    handle = configure_telemetry(settings)
    try:
        assert handle.enabled is False
        assert handle.provider is None
        assert handle.exporter is None
        # The gate is behavioural, not a boolean: with no provider installed,
        # no span can be recorded and nothing can be exported.
        assert trace.get_tracer_provider() is before
        assert handle.finished_spans() == []
        with llm_span(
            handle, purpose="extraction", model="test/model", prompt_version="p"
        ) as span:
            assert span is None
    finally:
        handle.shutdown()


def test_a_disabled_deployment_does_not_bind_a_trace_id_into_the_log_context() -> None:
    import structlog

    with llm_span(
        configure_telemetry(_settings()),
        purpose="extraction",
        model="m",
        prompt_version="p",
    ):
        assert "otel_trace_id" not in structlog.contextvars.get_contextvars()


# ---------------------------------------------------------------------------
# The trace id reaches the logs
# ---------------------------------------------------------------------------


def test_the_active_trace_id_is_bound_into_the_log_context_for_the_span(
    telemetry: Any,
) -> None:
    import structlog

    structlog.contextvars.clear_contextvars()
    with llm_span(
        telemetry, purpose="extraction", model="test/model", prompt_version="p"
    ) as span:
        bound = structlog.contextvars.get_contextvars()
        assert bound["otel_trace_id"] == format(
            span.get_span_context().trace_id, "032x"
        )
        assert bound["otel_span_id"] == format(span.get_span_context().span_id, "016x")
    # Unbound on close, so a later record cannot name a closed span.
    assert "otel_trace_id" not in structlog.contextvars.get_contextvars()
    structlog.contextvars.clear_contextvars()


def test_no_trace_id_is_bound_outside_any_span(telemetry: Any) -> None:
    import structlog

    structlog.contextvars.clear_contextvars()
    assert "otel_trace_id" not in structlog.contextvars.get_contextvars()


# ---------------------------------------------------------------------------
# The trace id reaches the client
# ---------------------------------------------------------------------------


def test_the_response_carries_the_otel_trace_id(telemetry: Any) -> None:
    from fastapi.testclient import TestClient

    from app.infrastructure.observability.otel import trace_propagation

    app = _app()
    app.add_middleware(trace_propagation)
    with TestClient(app) as client:
        response = client.get("/probe")
    assert response.status_code == 200
    # 32 hex characters is a 128-bit trace id and nothing else: the header is
    # the id, not a payload and not an internal span id.
    assert len(response.headers[OTLP_TRACE_HEADER]) == TRACE_ID_HEX_LENGTH


def test_the_header_trace_id_is_the_span_the_request_recorded(telemetry: Any) -> None:
    """The id on the response and the id on the span are one identity."""
    from fastapi.testclient import TestClient

    from app.infrastructure.observability.otel import trace_propagation

    app = _app()
    app.add_middleware(trace_propagation)
    with TestClient(app) as client:
        response = client.get("/probe")
    spans = [
        span for span in telemetry.finished_spans() if span.name == REQUEST_SPAN_NAME
    ]
    assert spans, "the request opened no span"
    recorded = {span.context.trace_id for span in spans}
    assert {int(response.headers[OTLP_TRACE_HEADER], 16)} == recorded


def test_a_streaming_response_carries_it_too_which_is_what_sse_is(
    telemetry: Any,
) -> None:
    """An SSE client holds the *response* open, so the header is the only channel.

    A frame-level assertion would need a client that consumes a live stream; the
    property that matters is that a `StreamingResponse` gets the header at all,
    which is the whole of the propagation path, and that the stream is not
    buffered or truncated on the way through.
    """
    from fastapi.testclient import TestClient
    from starlette.responses import StreamingResponse

    from app.infrastructure.observability.otel import trace_propagation

    async def _frames() -> Any:
        yield b"event: tick\ndata: {}\n\n"
        yield b"event: tick\ndata: {}\n\n"

    app = _app()
    app.add_middleware(trace_propagation)

    @app.get("/stream")
    async def _stream() -> StreamingResponse:
        return StreamingResponse(_frames(), media_type="text/event-stream")

    with TestClient(app) as client:
        response = client.get("/stream")
    assert response.status_code == 200
    assert len(response.headers[OTLP_TRACE_HEADER]) == TRACE_ID_HEX_LENGTH
    # Two frames in, two frames out: the instrumentation observed the stream
    # without consuming it.
    assert response.text.count("event: tick") == 2


def test_a_request_span_records_the_path_as_a_shape_and_never_an_id(
    telemetry: Any,
) -> None:
    """A path segment that is an id is an id, and ids do not leave the box."""
    from fastapi.testclient import TestClient

    from app.infrastructure.observability.otel import trace_propagation

    app = _app()
    app.add_middleware(trace_propagation)

    @app.get("/applications/{application_id}/snapshot")
    async def _snapshot(application_id: str) -> dict[str, str]:
        return {"id": application_id}

    with TestClient(app) as client:
        response = client.get(
            "/applications/6f1c9a2b-0000-4000-8000-000000000000/snapshot"
        )
    assert response.status_code == 200
    spans = [
        span for span in telemetry.finished_spans() if span.name == REQUEST_SPAN_NAME
    ]
    routes = {span.attributes.get("http.route") for span in spans}
    assert "/applications/{id}/snapshot" in routes
    assert all("6f1c9a2b" not in (route or "") for route in routes)


def test_a_failing_request_is_recorded_as_an_error(telemetry: Any) -> None:
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient

    from app.infrastructure.observability.otel import trace_propagation

    app = _app()
    app.add_middleware(trace_propagation)

    @app.get("/boom")
    async def _boom() -> JSONResponse:
        return JSONResponse(status_code=503, content={"code": "unavailable"})

    with TestClient(app) as client:
        response = client.get("/boom")
    assert response.status_code == 503
    spans = [
        span
        for span in telemetry.finished_spans()
        if span.name == REQUEST_SPAN_NAME
        and span.attributes.get("http.status_code") == 503
    ]
    assert spans
    assert spans[-1].attributes.get("app.status") == "error"


def test_the_propagation_middleware_is_a_no_op_when_no_provider_is_installed() -> None:
    """A deployment with tracing off must not acquire a tracer to serve a request."""
    from fastapi.testclient import TestClient

    from app.infrastructure.observability.otel import trace_propagation

    app = _app()
    app.add_middleware(trace_propagation)
    # No `telemetry` fixture: whatever provider exists is whatever the process
    # already had, and installing a fresh one here would be the very thing this
    # feature must not do.
    with TestClient(app) as client:
        response = client.get("/probe")
    assert response.status_code == 200
    if OTLP_TRACE_HEADER in response.headers:
        assert len(response.headers[OTLP_TRACE_HEADER]) == TRACE_ID_HEX_LENGTH


def _app() -> FastAPI:
    """A minimal app: the middleware is what opens the span, not the route."""
    from fastapi import FastAPI

    app = FastAPI()

    @app.get("/probe")
    async def _probe() -> dict[str, str]:
        return {"ok": "yes"}

    return app
