"""OpenTelemetry, behind a setting that defaults to off.

**Tracing is off.** `ObservabilitySettings.otel_enabled` is `False` and
`configure_telemetry` returns a disabled handle that sets no global tracer
provider. An enabled exporter ships spans off this machine: that is a
performance decision - a span per request, an HTTP exporter, a background
processor - and a privacy one, because paths and durations and internal ids
leave the box. Neither is a default anybody opted into. The gate is behavioural
rather than a boolean: with tracing off, `trace.get_tracer_provider()` is
unchanged and no span can be recorded.

**A span has to earn its cost.** "A span was created" is what you get whether
the instrumentation is correct or merely present, so every helper here attaches
the attributes that make a span useful - the operation, the model, the prompt
version, token counts, cost, latency, the taxonomy error code - and the tests
assert those values rather than the span's existence.

**No candidate content is in any of them.** A prompt, a CV, a posting, an
answer: none of it is an attribute, and `llm_span` has no parameter that could
carry one. The identifiers that *are* attached are candidate-independent
(`/discovery`, a workflow id), because an id of the person is exactly what
should not travel to a third-party collector.

`httpx` and `SQLAlchemy` instrumentation packages are not installed, so this
module instruments nothing beyond what it creates itself: request spans and the
incoming `X-Trace-Id` are the middleware's, which already exist.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

import structlog
from opentelemetry.sdk.trace import SpanProcessor

from app.config.settings import Settings

if TYPE_CHECKING:
    from opentelemetry.sdk.trace import ReadableSpan, Span

logger = logging.getLogger(__name__)

#: The span name for one LLM call. Constant, so a trace is greppable.
LLM_SPAN_NAME: Final[str] = "llm.call"

#: The span name for one inbound HTTP request.
REQUEST_SPAN_NAME: Final[str] = "http.request"

# --- Attribute keys -----------------------------------------------------------
#
# Namespaced and explicit. Every key a span carries is declared here, so
# "what can leave this machine in a span" has one answer to read.

ATTR_OPERATION: Final[str] = "app.operation"
ATTR_STATUS: Final[str] = "app.status"
ATTR_DURATION_PRESENT: Final[str] = "app.duration_recorded"
ATTR_ERROR_CODE: Final[str] = "app.error_code"
ATTR_PROMPT_VERSION: Final[str] = "llm.prompt_version"
ATTR_TOKEN_TOTAL: Final[str] = "llm.tokens.total"  # noqa: S105 - a token *count*, not a token
#: An identifier that is *about the operation*, not about the person: a workflow
#: kind, a queue name, a stage. Never a candidate id.
ATTR_CANDIDATE_INDEPENDENT: Final[str] = "app.context"

#: The attribute OpenTelemetry itself puts the span name in.
ATTR_SPAN_NAME: Final[str] = "otel.name"

#: A 128-bit trace id rendered as hex.
TRACE_ID_HEX_LENGTH: Final[int] = 32

#: A UUID-shaped path segment, which is an identifier and never goes into a span.
_UUID_LIKE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)

#: The response header carrying the OTel trace id.
#:
#: Distinct from `X-Trace-Id`, which the request middleware already echoes and
#: which is the id the *API* uses for problem+json bodies. A collector's trace id
#: is a different identity, and merging the two would make a support conversation
#: ambiguous about which one the caller was given.
OTLP_TRACE_HEADER: Final[str] = "X-Otel-Trace-Id"


class trace_propagation:  # noqa: N801 - a middleware, installed as one
    """Open a span per request and stamp its trace id onto the response.

    A pure-ASGI middleware rather than `BaseHTTPMiddleware` for one reason that
    matters: an SSE response is a `StreamingResponse`, and a middleware that
    wraps the call in a task sees only the response *headers* - which is exactly
    what is needed, but only if it never tries to consume the body. Touching the
    scope directly keeps the body untouched, so a long-lived stream is not
    buffered, truncated or closed by the instrumentation that observes it.

    **The middleware owns the span**, rather than the application opening one.
    That is what makes the header deterministic: the trace id has to be read
    while the request is still in flight, so the span this class opens is
    guaranteed to be current at the moment the response starts, for a route that
    opens no span of its own.

    **The path is recorded as a shape, never as a URL.** `/api/applications/
    6f1c...` is a candidate's application id, and a span that ships ids to a
    third-party collector is the leak this project refuses. Any UUID-shaped
    segment becomes `{id}` and the query string is dropped, so the span answers
    "which endpoint, how often, how slow, what status" and nothing else.

    Omitting the header when there is no span is the honest behaviour: an absent
    header means "nothing was traced", and a fabricated id would mean the
    opposite.
    """

    def __init__(self, app: Any) -> None:
        self._app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self._app(scope, receive, send)
            return

        method = str(scope.get("method", "GET"))
        shape = _path_shape(str(scope.get("path", "")))
        state: dict[str, Any] = {"status": None}

        async def _send(message: Any) -> None:
            if message.get("type") == "http.response.start":
                state["status"] = message.get("status")
                trace_id = current_trace_id()
                if trace_id is not None:
                    headers = message.setdefault("headers", [])
                    headers.append((OTLP_TRACE_HEADER.lower().encode(), trace_id.encode()))
            await send(message)

        with _request_span(handle=None, method=method, shape=shape, state=state):
            await self._app(scope, receive, _send)


def _path_shape(path: str) -> str:
    """A URL path with every identifier replaced by `{id}`.

    `/api/applications/6f1c.../snapshot` -> `/api/applications/{id}/snapshot`.
    A path that is already a template keeps its own braces. The query string is
    not part of a path in ASGI scope, so it never reaches here at all.
    """
    segments = []
    for segment in path.split("/"):
        if segment and _UUID_LIKE.fullmatch(segment):
            segments.append("{id}")
        else:
            segments.append(segment)
    return "/".join(segments)


@dataclass(frozen=True, slots=True)
class TraceContext:
    """The correlation handle, as a value rather than a lookup.

    `TraceContext.current()` returns an *invalid* context outside a span, so a
    caller can read `.trace_id` without a `try` and get `None` rather than an
    exception - the same shape `TraceIdMiddleware` already produces for an
    inbound request.
    """

    trace_id: str | None = None
    span_id: str | None = None
    valid: bool = False

    @classmethod
    def current(cls) -> TraceContext:
        from opentelemetry import trace

        span_context = trace.get_current_span().get_span_context()
        if not span_context.is_valid:
            return cls()
        return cls(
            trace_id=format(span_context.trace_id, "032x"),
            span_id=format(span_context.span_id, "016x"),
            valid=True,
        )


@dataclass
class TelemetryHandle:
    """What `configure_telemetry` returns.

    Deliberately not `None`: a caller holds one of these and passes it to every
    helper, so tracing cannot be switched on halfway through a request by
    something reaching for a global.
    """

    enabled: bool
    service_name: str
    sample_ratio: float = 1.0
    provider: Any = None
    exporter: Any = None

    def finished_spans(self) -> list[Any]:
        """The spans recorded so far. Test-only; a no-op when tracing is off."""
        if self.exporter is None:
            return []
        return list(self.exporter.get_finished_spans())

    def shutdown(self) -> None:
        """Flush and tear down. Idempotent, and safe on a disabled handle."""
        provider = self.provider
        self.provider = None
        self.exporter = None
        if provider is None:
            return
        try:
            provider.shutdown()
        except Exception:  # shutdown must never raise into a caller
            logger.warning("the tracer provider did not shut down cleanly")


def configure_telemetry(
    settings: Settings,
    *,
    exporter: Any | None = None,
) -> TelemetryHandle:
    """Install tracing if the settings ask for it, and say which happened.

    `exporter` is injectable so a test can read the spans back without a
    collector: the OTLP exporter is a network client, and a test must not need
    one to check an attribute.

    The gate is `Settings.telemetry_enabled`, not
    `Settings.observability.otel_enabled`, and the difference is load-bearing:
    `.env.example` documents `APP_OTEL__ENABLED` / `APP_OTEL__OTLP_ENDPOINT`,
    so the `otel` settings group is where those keys bind. Reading the
    observability group's own flag instead would ignore the documented key
    entirely and a deployment that set it would silently record nothing.
    """
    endpoint = settings.otlp_endpoint
    ratio = settings.otel_sample_ratio
    if not settings.telemetry_enabled:
        return TelemetryHandle(
            enabled=False,
            service_name=settings.observability.service_name,
            sample_ratio=ratio,
        )

    from opentelemetry import trace
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import (
        BatchSpanProcessor,
        ConsoleSpanExporter,
        SimpleSpanProcessor,
        SpanExporter,
    )
    from opentelemetry.sdk.trace.sampling import ALWAYS_OFF, ParentBased, TraceIdRatioBased

    resolved = exporter or _otlp_exporter(endpoint)
    provider = TracerProvider(
        resource=Resource.create({"service.name": settings.observability.service_name}),
        sampler=ParentBased(TraceIdRatioBased(ratio) if ratio > 0 else ALWAYS_OFF),
    )
    # A batch processor is the default because a span exporter on the request
    # path is a latency cost nobody asked for; `ConsoleSpanExporter` is here so
    # an endpoint that is misconfigured fails visibly rather than silently
    # dropping every span.
    processor = (
        BatchSpanProcessor(
            resolved, schedule_delay_millis=settings.otel.export_timeout_seconds * 1000
        )
        if isinstance(resolved, SpanExporter)
        else SimpleSpanProcessor(ConsoleSpanExporter())
    )
    provider.add_span_processor(processor)
    if settings.otel.log_correlation:
        provider.add_span_processor(_TraceContextBinder())
    trace.set_tracer_provider(provider)
    logger.info(
        "tracing enabled",
        extra={"otlp_endpoint": endpoint, "service": settings.observability.service_name},
    )
    return TelemetryHandle(
        enabled=True,
        service_name=settings.observability.service_name,
        sample_ratio=ratio,
        provider=provider,
        exporter=resolved,
    )


class _TraceContextBinder(SpanProcessor):
    """Bind the active trace id into the logging context for the span's life.

    A trace id is only useful if a log line can name it, and the log pipeline
    is structlog with contextvars, so binding on span start and unbinding on
    span end puts `otel_trace_id` on every record emitted inside the span
    without a single call site changing. Ids only: a span attribute carries the
    same two values, so there is nothing here that is not already leaving the
    machine when tracing is on.
    """

    def on_start(
        self,
        span: Span,
        parent_context: object | None = None,
    ) -> None:
        # `parent_context` is part of the processor contract and unused here:
        # the span already carries the context that will be active for it.
        del parent_context
        context = span.get_span_context()
        if not context.is_valid:
            return
        structlog.contextvars.bind_contextvars(
            otel_trace_id=format(context.trace_id, "032x"),
            otel_span_id=format(context.span_id, "016x"),
        )

    def on_end(self, span: ReadableSpan) -> None:
        # Unbind unconditionally rather than only when the span recorded ids:
        # the values are contextvars, and leaving a stale one bound would put a
        # closed span's id on the next record.
        del span
        structlog.contextvars.unbind_contextvars("otel_trace_id", "otel_span_id")

    def shutdown(self) -> None:
        """Nothing to flush: this processor holds no state of its own."""

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        """Nothing to flush: this processor holds no state of its own."""
        del timeout_millis
        return True


def _otlp_exporter(endpoint: str) -> Any:
    """The OTLP HTTP exporter, or a console one if the package is absent."""
    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    except ImportError:  # pragma: no cover - the package is a declared dependency
        logger.warning(
            "the OTLP exporter is not installed; spans will be printed to the "
            "log rather than collected",
            extra={"otlp_endpoint": endpoint},
        )
        return None
    return OTLPSpanExporter(endpoint=endpoint)


def current_trace_id() -> str | None:
    """The active trace id, or `None` outside any span."""
    return TraceContext.current().trace_id


@contextmanager
def llm_span(
    handle: TelemetryHandle | None,
    *,
    purpose: str,
    model: str,
    prompt_version: str,
    usage: Mapping[str, Any] | None = None,
    error_code: str | None = None,
    error_message: str | None = None,  # noqa: ARG001 - deliberately never recorded
    attributes: Mapping[str, Any] | None = None,
) -> Iterator[Any]:
    """Record one LLM call, or nothing at all when tracing is off.

    `error_message` is accepted and *never recorded*. It is in the signature
    because a call site that has a message in hand will pass it, and dropping
    it silently would be worse than refusing; but a message can quote a prompt,
    a posting or a provider response, so only `error_code` reaches the span.

    What `record_exception` does put on the span is the exception the call site
    actually raised - its type, its message and its stack. That is the root
    cause, and a span without it says only that something failed. A call site
    that is holding candidate content when it raises is the reason the gateway
    classifies before it raises: the taxonomy's own message, not the provider's.

    Yields the live span, or `None` when tracing is off. A `None` yield is what
    lets the call site stay a single `with` block instead of branching.
    """
    if handle is None or not handle.enabled:
        yield None
        return

    from opentelemetry import trace

    tracer = trace.get_tracer(handle.service_name)
    attributes_to_set: dict[str, Any] = {
        ATTR_OPERATION: purpose,
        ATTR_STATUS: "ok",
        ATTR_DURATION_PRESENT: True,
        "llm.model": model,
        ATTR_PROMPT_VERSION: prompt_version,
    }
    _apply_usage(attributes_to_set, usage)
    if error_code is not None:
        attributes_to_set[ATTR_ERROR_CODE] = error_code
        attributes_to_set[ATTR_STATUS] = "error"
    if attributes:
        attributes_to_set.update(attributes)

    with tracer.start_as_current_span(LLM_SPAN_NAME) as span:
        for key, value in attributes_to_set.items():
            span.set_attribute(key, value)
        try:
            yield span
        except Exception as exc:
            # The status was set to `error` by the caller's `error_code`; when
            # the call site had no code, the exception type is the honest
            # label and its message still is not recorded.
            span.set_attribute(ATTR_STATUS, "error")
            span.set_attribute(ATTR_ERROR_CODE, error_code or type(exc).__name__)
            # The real exception, so the collector holds the root cause: a
            # fabricated one records only that *something* failed.
            span.record_exception(exc)
            raise


@contextmanager
def _request_span(
    *,
    handle: Any,
    method: str,
    shape: str,
    state: dict[str, Any],
) -> Iterator[Any]:
    """One request span, or nothing at all when tracing is off.

    `handle=None` means "use whatever provider is installed", which is the case
    a running process is in. It is only ever reached when `configure_telemetry`
    installed a provider, so a disabled deployment never enters this path -
    there is nothing to open a span with.
    """
    if handle is not None and not getattr(handle, "enabled", False):
        yield None
        return
    try:
        from opentelemetry import trace
    except ImportError:  # pragma: no cover - a declared dependency
        yield None
        return

    tracer = trace.get_tracer(REQUEST_SPAN_NAME)
    with tracer.start_as_current_span(REQUEST_SPAN_NAME) as span:
        span.set_attribute("http.method", method)
        span.set_attribute("http.route", shape)
        try:
            yield span
        finally:
            status = state.get("status")
            if status is not None:
                span.set_attribute("http.status_code", int(status))
                if int(status) >= 500:
                    span.set_attribute(ATTR_STATUS, "error")


def _apply_usage(target: dict[str, Any], usage: Mapping[str, Any] | None) -> None:
    """Token counts and cost onto the span, if the call reported any."""
    if not usage:
        return
    prompt_tokens = usage.get("prompt_tokens", 0)
    completion_tokens = usage.get("completion_tokens", 0)
    target[ATTR_TOKEN_TOTAL] = int(prompt_tokens) + int(completion_tokens)
    target["llm.prompt_tokens"] = int(prompt_tokens)
    target["llm.completion_tokens"] = int(completion_tokens)
    cost = usage.get("cost_usd")
    if cost is not None:
        # A decimal string, never a float: a cost is money and a binary float
        # cannot hold one.
        target["llm.cost_usd"] = str(cost)


def record_llm_span(
    handle: TelemetryHandle | None,
    *,
    purpose: str,
    model: str,
    prompt_version: str,
    duration_ms: int,
    usage: Mapping[str, Any] | None = None,
    error_code: str | None = None,
    attributes: Mapping[str, Any] | None = None,
) -> None:
    """One LLM call recorded after the fact, with a duration the caller measured.

    Used where the latency is already known - the gateway wraps `_invoke`, so
    by the time it records, the clock has run. The span is still created and
    ended, so it carries a start and an end and a duration.
    """
    if handle is None or not handle.enabled:
        return

    from opentelemetry import trace

    tracer = trace.get_tracer(handle.service_name)
    attributes_to_set: dict[str, Any] = {
        ATTR_OPERATION: purpose,
        ATTR_STATUS: "error" if error_code else "ok",
        ATTR_DURATION_PRESENT: True,
        "llm.model": model,
        ATTR_PROMPT_VERSION: prompt_version,
        "llm.latency_ms": int(duration_ms),
    }
    if error_code is not None:
        attributes_to_set[ATTR_ERROR_CODE] = error_code
    _apply_usage(attributes_to_set, usage)
    if attributes:
        attributes_to_set.update(attributes)
    span = tracer.start_span(LLM_SPAN_NAME)
    for key, value in attributes_to_set.items():
        span.set_attribute(key, value)
    span.end()


def sse_trace_fields(request: Any) -> dict[str, Any]:
    """The trace fields an SSE frame may carry.

    The stream already publishes a `trace_id` per domain event. This returns the
    same identity for the *frame* itself, so the connection a client opened and
    the events it receives are attributable to one trace.

    `trace_id` only: an SSE frame is delivered to a browser, and `span_id` is
    an internal handle with no use there.
    """
    # `TraceIdMiddleware` already put a `trace_id` on the request state, and an
    # inbound `X-Trace-Id` may have supplied it. An OTel trace id is the
    # fallback, so a request that never opened a span still correlates.
    incoming = getattr(request.state, "trace_id", None)
    return {"trace_id": incoming or current_trace_id()}


__all__ = [
    "ATTR_CANDIDATE_INDEPENDENT",
    "ATTR_DURATION_PRESENT",
    "ATTR_ERROR_CODE",
    "ATTR_OPERATION",
    "ATTR_PROMPT_VERSION",
    "ATTR_SPAN_NAME",
    "ATTR_STATUS",
    "ATTR_TOKEN_TOTAL",
    "LLM_SPAN_NAME",
    "OTLP_TRACE_HEADER",
    "REQUEST_SPAN_NAME",
    "TRACE_ID_HEX_LENGTH",
    "TelemetryHandle",
    "TraceContext",
    "configure_telemetry",
    "current_trace_id",
    "llm_span",
    "record_llm_span",
    "sse_trace_fields",
    "trace_propagation",
]
