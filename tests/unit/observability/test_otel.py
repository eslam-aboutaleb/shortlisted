"""Unit tests: tracing is a setting, not a default.

Two claims are pinned here, and they are different in kind.

**Tracing is off unless a setting turns it on.** An enabled exporter ships
spans off this machine. That is a performance decision (a span per request, a
batch processor, an HTTP exporter on a thread) and a privacy one (request
paths, durations, internal ids leave the box) that nobody asked for. So
`configure_telemetry` with the default settings must leave the global tracer
provider untouched, and a test asserts that rather than trusting the default
value.

**A span is only worth having if its attributes are right.** "A span was
created" proves nothing - it is what you get whether the instrumentation is
correct or merely present. What has to be true is that a span names the
operation, carries no candidate content, and records a duration. So the tests
below assert the attribute keys and values, and assert the *absence* of
anything that could be a prompt, an answer or a posting.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from app.infrastructure.observability.otel import (
    ATTR_CANDIDATE_INDEPENDENT,
    ATTR_DURATION_PRESENT,
    ATTR_ERROR_CODE,
    ATTR_OPERATION,
    ATTR_PROMPT_VERSION,
    ATTR_STATUS,
    ATTR_TOKEN_TOTAL,
    LLM_SPAN_NAME,
    TraceContext,
    configure_telemetry,
    current_trace_id,
    llm_span,
    record_llm_span,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _no_provider_escapes_this_file() -> Iterator[None]:
    """Stop this file from deciding whether another file's tests pass.

    `configure_telemetry` installs the global tracer provider through
    `trace.set_tracer_provider`, which installs at most once per process, and
    `TelemetryHandle.shutdown()` shuts the provider down without removing it
    from that global. So a file that enables tracing leaves behind a
    *shut-down* provider, and a later test asserting that tracing is off then
    opens a span against it. Restoring the global around every test here makes
    this file's effect on the rest of the suite zero, and makes the "off" tests
    mean what they say whichever order the suite runs in.
    """
    from opentelemetry import trace

    previous = trace._TRACER_PROVIDER
    try:
        yield
    finally:
        trace._TRACER_PROVIDER = previous


# ---------------------------------------------------------------------------
# The gate
# ---------------------------------------------------------------------------


def test_tracing_is_off_by_default() -> None:
    from app.config.settings import load_settings

    settings = load_settings(
        _env_file=None,
        environment="test",
        llm={
            "models": {
                "extraction": "test/extraction",
                "classification": "test/classification",
                "embeddings": "test/embeddings",
                "job_matching": "test/matching",
                "answer_generation": "test/answers",
                "validation": "test/validation",
            }
        },
    )
    assert settings.observability.otel_enabled is False


def test_configuring_with_tracing_off_leaves_no_tracer_provider_behind() -> None:
    """The gate is behavioural: no provider, so no spans can be exported."""
    from opentelemetry import trace

    from app.config.settings import load_settings

    settings = load_settings(
        _env_file=None,
        environment="test",
        llm={
            "models": {
                "extraction": "test/extraction",
                "classification": "test/classification",
                "embeddings": "test/embeddings",
                "job_matching": "test/matching",
                "answer_generation": "test/answers",
                "validation": "test/validation",
            }
        },
    )
    before = trace.get_tracer_provider()
    handle = configure_telemetry(settings)
    try:
        assert handle.enabled is False
        assert trace.get_tracer_provider() is before
    finally:
        handle.shutdown()


def test_a_disabled_handle_produces_no_span_and_no_trace_id() -> None:
    from app.config.settings import load_settings

    settings = load_settings(
        _env_file=None,
        environment="test",
        llm={
            "models": {
                "extraction": "test/extraction",
                "classification": "test/classification",
                "embeddings": "test/embeddings",
                "job_matching": "test/matching",
                "answer_generation": "test/answers",
                "validation": "test/validation",
            }
        },
    )
    handle = configure_telemetry(settings)
    try:
        with llm_span(
            handle, purpose="extraction", model="test/model", prompt_version="p"
        ) as span:
            assert span is None
        assert current_trace_id() is None
    finally:
        handle.shutdown()


def test_a_disabled_llm_span_is_still_usable_as_a_context_manager() -> None:
    """The call site must not have to branch on whether tracing is on."""
    from app.config.settings import load_settings

    settings = load_settings(
        _env_file=None,
        environment="test",
        llm={
            "models": {
                "extraction": "test/extraction",
                "classification": "test/classification",
                "embeddings": "test/embeddings",
                "job_matching": "test/matching",
                "answer_generation": "test/answers",
                "validation": "test/validation",
            }
        },
    )
    handle = configure_telemetry(settings)
    try:
        with llm_span(
            handle, purpose="extraction", model="test/model", prompt_version="p"
        ) as span:
            # The body still runs; only the recording is skipped.
            span is None or span.set_attribute(ATTR_STATUS, "ok")
    finally:
        handle.shutdown()


# ---------------------------------------------------------------------------
# The attributes
# ---------------------------------------------------------------------------


@pytest.fixture
def tracing() -> Any:
    """A real SDK tracer provider with an in-memory exporter."""
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    previous = trace.get_tracer_provider()
    trace._TRACER_PROVIDER = provider
    from app.infrastructure.observability.otel import TelemetryHandle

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


def _attributes(handle: Any, **kwargs: Any) -> dict[str, Any]:
    with llm_span(handle, **kwargs):
        pass
    spans = handle.finished_spans()
    assert len(spans) == 1
    return dict(spans[0].attributes)


def test_a_span_is_named_after_the_operation(tracing: Any) -> None:
    attributes = _attributes(
        tracing, purpose="answer_generation", model="gpt-x", prompt_version="pv-1"
    )
    assert attributes[ATTR_OPERATION] == "answer_generation"
    # The span *name* is a property of the span, not one of its attributes.
    with llm_span(
        tracing, purpose="answer_generation", model="gpt-x", prompt_version="pv-1"
    ):
        pass
    assert tracing.finished_spans()[-1].name == LLM_SPAN_NAME


def test_a_span_records_the_model_and_prompt_version(tracing: Any) -> None:
    attributes = _attributes(
        tracing, purpose="extraction", model="gpt-x", prompt_version="pv-7"
    )
    assert attributes["llm.model"] == "gpt-x"
    assert attributes[ATTR_PROMPT_VERSION] == "pv-7"


def test_a_span_records_token_counts_and_a_cost(tracing: Any) -> None:
    attributes = _attributes(
        tracing,
        purpose="extraction",
        model="gpt-x",
        prompt_version="pv-1",
        usage={"prompt_tokens": 120, "completion_tokens": 30, "cost_usd": "0.0031"},
    )
    assert attributes[ATTR_TOKEN_TOTAL] == 150
    assert attributes["llm.cost_usd"] == "0.0031"


def test_a_span_records_the_error_code_and_never_the_error_message(
    tracing: Any,
) -> None:
    attributes = _attributes(
        tracing,
        purpose="extraction",
        model="gpt-x",
        prompt_version="pv-1",
        error_code="transient",
        error_message="Eight years of distributed systems, quote 550",
    )
    assert attributes[ATTR_ERROR_CODE] == "transient"
    assert "Eight years" not in str(attributes)
    assert "550" not in str(attributes)


def test_a_span_carries_a_duration(tracing: Any) -> None:
    """A span with no end time is a span that says nothing about performance."""
    with llm_span(tracing, purpose="extraction", model="gpt-x", prompt_version="pv-1"):
        pass
    span = tracing.finished_spans()[0]
    assert span.start_time is not None
    assert span.end_time is not None
    assert span.end_time >= span.start_time
    assert span.attributes[ATTR_DURATION_PRESENT] is True


def test_a_span_reports_success(tracing: Any) -> None:
    assert (
        _attributes(tracing, purpose="extraction", model="m", prompt_version="p")[
            ATTR_STATUS
        ]
        == "ok"
    )


def test_a_span_reports_a_failure_without_swallowing_the_exception(
    tracing: Any,
) -> None:
    with (
        pytest.raises(RuntimeError, match="boom"),
        llm_span(
            tracing,
            purpose="extraction",
            model="m",
            prompt_version="p",
            error_code="unknown",
        ),
    ):
        raise RuntimeError("boom")
    span = tracing.finished_spans()[0]
    assert span.attributes[ATTR_STATUS] == "error"
    assert span.attributes[ATTR_ERROR_CODE] == "unknown"


def _exception_events(handle: Any) -> list[tuple[Any, Any]]:
    """Every `(exception.type, exception.message)` the span recorded.

    The span's own context manager records the propagating exception too, so a
    re-raised failure legitimately appears twice. What matters is the set: the
    real exception is in it, and a fabricated placeholder is not.
    """
    span = handle.finished_spans()[-1]
    recorded: list[tuple[Any, Any]] = []
    for event in span.events:
        if event.name != "exception" or event.attributes is None:
            continue
        attributes = dict(event.attributes)
        recorded.append(
            (attributes.get("exception.type"), attributes.get("exception.message"))
        )
    return recorded


def test_a_span_records_the_exception_the_call_site_actually_raised(
    tracing: Any,
) -> None:
    """The defect: `type(Exception).__name__` is the string `"type"`.

    A span built that way records a fabricated `Exception("type")`, so the
    collector holds a placeholder instead of the failure and the root cause
    never reaches it. What has to be on the span is the exception that was
    raised - its own type and its own message.
    """
    with (
        pytest.raises(ValueError, match="provider rejected the payload"),
        llm_span(tracing, purpose="extraction", model="m", prompt_version="p"),
    ):
        raise ValueError("provider rejected the payload")

    assert set(_exception_events(tracing)) == {
        ("ValueError", "provider rejected the payload"),
    }


def test_the_error_code_falls_back_to_the_exception_type_and_never_to_a_placeholder(
    tracing: Any,
) -> None:
    """No code from the call site: the type names the failure, honestly."""
    with (
        pytest.raises(TimeoutError),
        llm_span(tracing, purpose="extraction", model="m", prompt_version="p"),
    ):
        raise TimeoutError("read timed out")

    span = tracing.finished_spans()[-1]
    assert span.attributes[ATTR_ERROR_CODE] == "TimeoutError"
    assert span.attributes[ATTR_ERROR_CODE] != "unrecorded"
    assert span.attributes[ATTR_ERROR_CODE] != "type"
    assert set(_exception_events(tracing)) == {("TimeoutError", "read timed out")}


def test_an_error_code_from_the_call_site_still_wins_over_the_exception_type(
    tracing: Any,
) -> None:
    """A classified code is the taxonomy's vocabulary; the type is the fallback."""
    with (
        pytest.raises(RuntimeError),
        llm_span(
            tracing,
            purpose="extraction",
            model="m",
            prompt_version="p",
            error_code="transient",
        ),
    ):
        raise RuntimeError("provider said try again")

    span = tracing.finished_spans()[-1]
    assert span.attributes[ATTR_ERROR_CODE] == "transient"
    assert set(_exception_events(tracing)) == {
        ("RuntimeError", "provider said try again")
    }


def test_a_span_that_succeeds_records_no_exception(tracing: Any) -> None:
    """No exception means no exception event: the absence is the evidence."""
    with llm_span(tracing, purpose="extraction", model="m", prompt_version="p"):
        pass
    assert _exception_events(tracing) == []


# ---------------------------------------------------------------------------
# No candidate content
# ---------------------------------------------------------------------------


def test_the_span_signature_has_no_parameter_through_which_content_could_enter() -> (
    None
):
    """The structural guarantee: there is no `messages` parameter to forget."""
    import inspect

    parameters = set(inspect.signature(llm_span).parameters) - {"handle"}
    assert parameters == {
        "purpose",
        "model",
        "prompt_version",
        "usage",
        "error_code",
        "error_message",
        "attributes",
    }
    assert not parameters & {
        "messages",
        "prompt",
        "text",
        "answer",
        "cv",
        "job_description",
    }


def test_no_span_attribute_key_is_named_for_candidate_content(tracing: Any) -> None:
    """Whatever the caller passes in `attributes`, the built-ins stay clean."""
    attributes = _attributes(
        tracing,
        purpose="extraction",
        model="m",
        prompt_version="p",
        attributes={"extra": "value"},
    )
    for key in attributes:
        assert not any(
            word in key.lower()
            for word in ("message", "answer", "cv", "prompt_text", "content")
        )


def test_the_candidate_independent_attribute_names_what_is_allowed(
    tracing: Any,
) -> None:
    """Identifiers that are not about the person may be attached explicitly."""
    attributes = _attributes(
        tracing,
        purpose="extraction",
        model="m",
        prompt_version="p",
        attributes={ATTR_CANDIDATE_INDEPENDENT: "discovery.sweep"},
    )
    assert attributes[ATTR_CANDIDATE_INDEPENDENT] == "discovery.sweep"


def test_record_llm_span_writes_the_same_attributes_without_a_context_manager(
    tracing: Any,
) -> None:
    """The one-shot form, for a call site that already measured its own duration."""
    record_llm_span(
        tracing,
        purpose="extraction",
        model="m",
        prompt_version="p",
        duration_ms=1234,
    )
    span = tracing.finished_spans()[0]
    assert span.attributes["llm.latency_ms"] == 1234
    assert span.attributes[ATTR_STATUS] == "ok"


def test_the_recorded_span_has_a_duration_when_duration_is_supplied(
    tracing: Any,
) -> None:
    record_llm_span(
        tracing, purpose="extraction", model="m", prompt_version="p", duration_ms=5
    )
    span = tracing.finished_spans()[0]
    assert span.end_time is not None
    assert span.attributes[ATTR_DURATION_PRESENT] is True


def test_a_trace_id_is_available_inside_a_span_and_gone_outside_it(
    tracing: Any,
) -> None:
    """The correlation handle a log line needs, and only while one is open."""
    assert current_trace_id() is None
    with llm_span(tracing, purpose="extraction", model="m", prompt_version="p"):
        inside = current_trace_id()
    assert inside is not None
    assert len(inside) == 32  # a 128-bit trace id as hex
    assert current_trace_id() is None


def test_a_span_context_carries_the_trace_id_for_logs_and_sse(tracing: Any) -> None:
    with llm_span(tracing, purpose="extraction", model="m", prompt_version="p"):
        context = TraceContext.current()
        span_id = context.span_id
    assert context.trace_id is not None
    assert context.valid is True
    assert span_id is not None and len(span_id) == 16
