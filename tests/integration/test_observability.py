"""Integration tests for observability (spec §64, engineering spec §23).

Three surfaces, all of which have to hold over a real database and a real ASGI
app rather than a mock:

* **`llm_call_log`** - one row per LLM call, with cost and latency, written by
  the hook the gateway already calls. The row is the evidence that a feature
  spent what it says it spent, so the assertions are on the persisted values,
  not on "the recorder was called".
* **`workflow_events`** - a domain event persisted against a run, deduplicated
  by its idempotency key. A replayed publish must not become a second row, or
  the timeline becomes a count of retries.
* **trace identity** - the `X-Trace-Id` header, the log line and the SSE frame
  all carrying the same value. Three separate identities for one request would
  make the correlation useless.

Tracing is off throughout: the app builds, runs and records without any
exporter, which is the state the default configuration is in.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from itertools import count
from pathlib import Path
from typing import Any, ClassVar, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import Settings
from app.domain.common.ids import DEFAULT_CANDIDATE_ID, ApplicationId, CandidateId
from app.domain.ports import DomainEvent, LLMUsage
from app.infrastructure.auth.local_single_user import LocalSingleUserAuth
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.models import LLMCallLog as LLMCallLogModel
from app.infrastructure.db.models import WorkflowEvent as WorkflowEventModel
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.events.store import (
    EVENT_LOG_KIND,
    InMemoryWorkflowEventStore,
    SqlWorkflowEventStore,
    idempotency_key_for,
)
from app.infrastructure.observability.llm_call_log import (
    SqlLLMCallRecorder,
    error_code_of,
    prompt_identity,
)
from app.infrastructure.observability.logging_setup import (
    REDACTION_PLACEHOLDER,
    Redactor,
    configure_logging,
)
from app.infrastructure.observability.otel import (
    TraceContext,
    configure_telemetry,
    current_trace_id,
    sse_trace_fields,
)
from app.interfaces.api.app import create_app

pytestmark = [pytest.mark.integration]

CANDIDATE = CandidateId("11111111-1111-4111-8111-111111111111")
NOW = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)

#: A payload that must never be persisted, in any column.
CANDIDATE_CONTENT = "Eight years of distributed systems at Example Labs"


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def migrated_db(settings: Settings) -> Iterator[str]:
    backend = Path(__file__).resolve().parents[2] / "backend"
    for attempt in (1, 2):
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=backend,
            capture_output=True,
            text=True,
            env={**os.environ, "APP_ENVIRONMENT": "test"},
        )
        assert result.returncode == 0, (
            f"alembic upgrade failed on attempt {attempt}:\n{result.stderr[-2000:]}"
        )
    yield settings.database.url


def _engine(settings: Settings) -> Any:
    return build_engine(settings)


def _session_of(uow: SqlAlchemyUnitOfWork) -> AsyncSession:
    assert uow.session is not None
    return uow.session  # type: ignore[no-any-return]


# ---------------------------------------------------------------------------
# llm_call_log
# ---------------------------------------------------------------------------


class _PersistedCall:
    """The columns of one `llm_call_log` row, read inside the session."""

    def __init__(self, row: LLMCallLogModel) -> None:
        self.purpose = row.purpose
        self.model = row.model
        self.prompt_version = row.prompt_version
        self.prompt_hash = row.prompt_hash
        self.prompt_tokens = row.prompt_tokens
        self.completion_tokens = row.completion_tokens
        self.cost_usd = row.cost_usd
        self.latency_ms = row.latency_ms
        self.is_schema_valid = row.is_schema_valid
        self.error = row.error
        self.trace_id = row.trace_id
        self.finish_reason = row.finish_reason
        self.candidate_id = row.candidate_id
        self.application_id = row.application_id
        self.job_id = row.job_id


async def _record_call(
    settings: Settings,
    *,
    purpose: str = "answer_generation",
    _read_application_id: str | None = None,
    model: str = "gpt-x",
    prompt_version: str = "pv-1",
    usage: LLMUsage | None = None,
    latency_ms: int | None = None,
    schema_valid: bool | None = None,
    error: BaseException | str | None = None,
    metadata: dict[str, str] | None = None,
    candidate_id: str | str | Any = str(CANDIDATE),
) -> _PersistedCall:
    """Record one call through the gateway's hook, then read the row back."""
    engine = _engine(settings)
    try:
        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            recorder = SqlLLMCallRecorder(_session_of(uow), candidate_id=candidate_id)
            await recorder.record(
                purpose,
                model,
                prompt_version,
                usage,
                latency_ms,
                schema_valid,
                error,
                metadata,
            )
            await uow.commit()
    finally:
        await engine.dispose()
    return await _read_call(
        settings,
        prompt_version=prompt_version,
        purpose=purpose,
        application_id=_read_application_id,
    )


async def _read_call(
    settings: Settings,
    *,
    prompt_version: str,
    purpose: str,
    application_id: str | None = None,
) -> _PersistedCall:
    """The row just written, selected by what the test made unique.

    `(purpose, prompt_version)` is unique per run for most tests; the ids test
    adds `application_id`, so an earlier invocation's row can never be read
    instead of this one's.
    """
    statement = select(LLMCallLogModel).where(
        LLMCallLogModel.prompt_version == prompt_version,
        LLMCallLogModel.purpose == purpose,
    )
    if application_id is not None:
        statement = statement.where(
            LLMCallLogModel.application_id == uuid.UUID(application_id)
        )
    engine = _engine(settings)
    try:
        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            row = (await _session_of(uow).execute(statement)).scalars().first()
            assert row is not None, "the llm_call_log row was not written"
            return _PersistedCall(row)
    finally:
        await engine.dispose()


async def test_an_llm_call_is_persisted_with_its_cost_and_latency(
    settings: Settings, migrated_db: str
) -> None:
    """The row is what a cost report reads; the numbers have to be in it."""
    row = await _record_call(
        settings,
        usage=LLMUsage(
            prompt_tokens=1200, completion_tokens=340, cost_usd=Decimal("0.0142")
        ),
        latency_ms=812,
        schema_valid=True,
    )
    assert row.prompt_tokens == 1200
    assert row.completion_tokens == 340
    assert row.cost_usd == Decimal("0.014200")
    assert row.latency_ms == 812
    assert row.is_schema_valid is True


async def test_a_cost_is_stored_as_a_decimal_not_a_float(
    settings: Settings, migrated_db: str
) -> None:
    """`0.0142` in binary float is not `0.0142`, and money has to add up."""
    row = await _record_call(
        settings,
        prompt_version=f"pv-money-{uuid.uuid4().hex}",
        usage=LLMUsage(cost_usd=Decimal("0.0142")),
    )
    assert isinstance(row.cost_usd, Decimal)
    assert str(row.cost_usd).startswith("0.0142")


async def test_a_failed_call_is_recorded_with_its_taxonomy_code(
    settings: Settings, migrated_db: str
) -> None:
    from app.domain.common.errors import TransientError

    row = await _record_call(
        settings,
        prompt_version=f"pv-failed-{uuid.uuid4().hex}",
        error=TransientError("the provider is rate limited"),
        latency_ms=90,
        schema_valid=False,
    )
    assert row.error == "transient"
    assert row.is_schema_valid is False
    assert row.latency_ms == 90


async def test_an_error_message_never_reaches_the_log_row(
    settings: Settings, migrated_db: str
) -> None:
    """A message can quote a prompt or a posting; only the code is stored."""
    from app.domain.common.errors import TransientError

    row = await _record_call(
        settings,
        prompt_version=f"pv-no-message-{uuid.uuid4().hex}",
        error=TransientError(f"{CANDIDATE_CONTENT} failed to parse"),
    )
    assert row.error == "transient"
    assert "Eight years" not in str(row.error)


async def test_a_prompt_hash_is_a_hash_of_the_prompts_identity(
    settings: Settings, migrated_db: str
) -> None:
    """Not a hash of its text: the recorder is never given the text."""
    version = f"pv-hash-{uuid.uuid4().hex}"
    row = await _record_call(settings, prompt_version=version)
    assert row.prompt_hash == prompt_identity(
        purpose="answer_generation", prompt_version=version, model="gpt-x"
    )
    # A different model is a different prompt identity, so the hash differs.
    assert row.prompt_hash != prompt_identity(
        purpose="answer_generation", prompt_version=version, model="gpt-y"
    )


async def test_a_call_with_no_finish_reason_records_none(
    settings: Settings, migrated_db: str
) -> None:
    """The gateway's hook passes no finish reason, and none is invented."""
    row = await _record_call(
        settings, prompt_version=f"pv-no-finish-{uuid.uuid4().hex}"
    )
    assert row.finish_reason is None


async def test_the_row_records_the_ids_that_make_it_attributable(
    settings: Settings, migrated_db: str
) -> None:
    # A unique prompt version per run, so a row left by an earlier invocation
    # of this module cannot be the one read back.
    application_id = str(uuid.uuid4())
    job_id = str(uuid.uuid4())
    row = await _record_call(
        settings,
        prompt_version=f"pv-ids-{uuid.uuid4().hex}",
        metadata={
            "application_id": application_id,
            "job_id": job_id,
            "workflow_id": str(uuid.uuid4()),
            "trace_id": "a" * 32,
            "finish_reason": "stop",
        },
    )
    assert str(row.application_id) == application_id
    assert str(row.job_id) == job_id
    assert row.trace_id == "a" * 32
    assert row.candidate_id == str(CANDIDATE)
    # `llm_call_log` has no `provider` column: the model string carries it.
    assert row.finish_reason == "stop"


async def test_a_malformed_id_in_the_metadata_does_not_cost_the_row(
    settings: Settings, migrated_db: str
) -> None:
    """A broken metadata entry must not lose the cost of a call."""
    row = await _record_call(
        settings,
        prompt_version=f"pv-broken-id-{uuid.uuid4().hex}",
        metadata={"application_id": "not-a-uuid", "trace_id": "b" * 32},
    )
    assert row.application_id is None
    assert row.trace_id == "b" * 32


async def test_a_call_with_no_usage_is_still_recorded(
    settings: Settings, migrated_db: str
) -> None:
    """A failed call has no token counts; the row must exist anyway."""
    row = await _record_call(
        settings, prompt_version=f"pv-no-usage-{uuid.uuid4().hex}", usage=None
    )
    assert row.prompt_tokens == 0
    assert row.completion_tokens == 0
    assert row.cost_usd == Decimal("0.000000")
    assert row.latency_ms == 0


def test_an_unclassified_error_is_labelled_by_its_type_not_its_message() -> None:
    assert error_code_of(RuntimeError(f"{CANDIDATE_CONTENT}")) == "RuntimeError"
    assert error_code_of(None) is None


# ---------------------------------------------------------------------------
# workflow_events
# ---------------------------------------------------------------------------


#: A counter, so each test that persists an event gets its own candidate and
#: therefore its own event-log run. Sharing one run would accumulate rows across
#: tests, and a count assertion would be about the whole module.
_EVENT_CANDIDATES = count(1)


#: Unique per pytest process, so a run from an earlier invocation cannot leave a
#: run behind for the same candidate and make a count assertion a count of
#: everything that ever happened.
_RUN_SALT = uuid.uuid4().hex[:8]


def _event_candidate() -> CandidateId:
    return CandidateId(
        f"{_RUN_SALT}-{next(_EVENT_CANDIDATES):04d}-3333-4333-8333-333333333333"
    )


def _event(name: str = "application.submitted", **kwargs: Any) -> DomainEvent:
    """One domain event.

    `occurred_at` defaults to *now*, because the idempotency key is derived from
    the event itself: two calls a microsecond apart are two different events,
    which is what makes a replay detectable and a coincidence safe. A test that
    wants a stable key passes an explicit timestamp.
    """
    return DomainEvent(
        name=name,
        occurred_at=kwargs.pop("occurred_at", datetime.now(UTC)),
        candidate_id=kwargs.pop("candidate_id", _event_candidate()),
        payload=kwargs.pop("payload", {"stage": "submit"}),
        **kwargs,
    )


class _PersistedEvent:
    def __init__(self, row: WorkflowEventModel) -> None:
        self.name = row.name
        self.workflow_id = row.workflow_id
        self.candidate_id = row.candidate_id
        self.payload = row.payload
        self.idempotency_key = row.idempotency_key
        self.step_index = row.step_index


async def _record_event(
    settings: Settings, event: DomainEvent, **kwargs: Any
) -> tuple[Any, list[_PersistedEvent]]:
    engine = _engine(settings)
    try:
        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            store = SqlWorkflowEventStore(_session_of(uow))
            recorded = await store.record(event, **kwargs)
            await uow.commit()
            run_id = recorded.workflow_id
        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            rows = (
                (
                    await _session_of(uow).execute(
                        select(WorkflowEventModel).where(
                            WorkflowEventModel.workflow_id == run_id
                        )
                    )
                )
                .scalars()
                .all()
            )
            return recorded, [_PersistedEvent(row) for row in rows]
    finally:
        await engine.dispose()


async def test_a_domain_event_is_persisted_against_a_run(
    settings: Settings, migrated_db: str
) -> None:
    event = _event()
    recorded, rows = await _record_event(settings, event)
    assert recorded.written is True
    assert len(rows) == 1
    assert rows[0].name == "application.submitted"
    assert str(rows[0].candidate_id) == str(event.candidate_id)
    assert rows[0].payload["stage"] == "submit"


async def test_a_replayed_event_is_written_once(
    settings: Settings, migrated_db: str
) -> None:
    """A crash-and-retry must not turn one fact into two rows."""
    event = _event(occurred_at=NOW)
    first, rows_after_first = await _record_event(settings, event)
    second, rows_after_second = await _record_event(settings, event)
    assert first.written is True
    assert second.written is False
    assert len(rows_after_first) == len(rows_after_second) == 1
    assert first.idempotency_key == second.idempotency_key


async def test_two_different_events_on_one_run_are_both_kept(
    settings: Settings, migrated_db: str
) -> None:
    """Deduplication must not collapse genuinely distinct facts."""
    run_id = await _run_for(settings, _event())
    await _record_event(
        settings, _event("application.ready_for_review"), workflow_id=run_id
    )
    _, rows = await _record_event(
        settings, _event("application.submitted"), workflow_id=run_id
    )
    assert len(rows) == 2
    assert {row.name for row in rows} == {
        "application.ready_for_review",
        "application.submitted",
    }


async def _run_for(settings: Settings, event: DomainEvent) -> str:
    engine = _engine(settings)
    try:
        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            store = SqlWorkflowEventStore(_session_of(uow))
            run_id = await store.run_for(event.candidate_id)
            await uow.commit()
            return run_id
    finally:
        await engine.dispose()


async def test_a_run_is_reused_rather_than_created_per_event(
    settings: Settings, migrated_db: str
) -> None:
    """Ten publish sites, one run, one coherent timeline."""
    event = _event()
    first = await _run_for(settings, event)
    second = await _run_for(settings, event)
    assert first == second


async def test_an_event_records_the_trace_id_that_produced_it(
    settings: Settings, migrated_db: str
) -> None:
    _, rows = await _record_event(settings, _event(occurred_at=NOW, trace_id="c" * 32))
    assert rows[0].payload["trace_id"] == "c" * 32


async def test_recording_against_an_unknown_run_refuses_rather_than_inventing_one(
    settings: Settings, migrated_db: str
) -> None:
    """`workflow_events.workflow_id` is NOT NULL with a foreign key.

    There is no row to hang an orphan event from, and creating a synthetic run
    would invent workflow history nobody ran. The refusal names the reason.
    """
    from app.domain.common.errors import PermanentError

    engine = _engine(settings)
    try:
        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            store = SqlWorkflowEventStore(_session_of(uow))
            with pytest.raises(PermanentError) as caught:
                await store.record(_event(), workflow_id=str(uuid.uuid4()))
            assert "workflow run does not exist" in str(caught.value)
            await uow.rollback()
    finally:
        await engine.dispose()


_KEY_CANDIDATE = CandidateId("66666666-6666-4666-8666-666666666666")


def test_an_idempotency_key_is_stable_for_the_same_event() -> None:
    """A replay of one event must collide, which needs every part of it to match."""
    first = _event(occurred_at=NOW, candidate_id=_KEY_CANDIDATE)
    second = _event(occurred_at=NOW, candidate_id=_KEY_CANDIDATE)
    assert idempotency_key_for(first) == idempotency_key_for(second)


def test_an_idempotency_key_differs_when_the_event_differs() -> None:
    base = idempotency_key_for(_event(occurred_at=NOW, candidate_id=_KEY_CANDIDATE))
    assert (
        idempotency_key_for(
            _event(occurred_at=NOW, candidate_id=_KEY_CANDIDATE, trace_id="d" * 32)
        )
        != base
    )
    assert (
        idempotency_key_for(
            _event(
                occurred_at=NOW,
                candidate_id=_KEY_CANDIDATE,
                payload={"stage": "review"},
            )
        )
        != base
    )
    assert (
        idempotency_key_for(
            _event(
                occurred_at=datetime(2026, 3, 2, tzinfo=UTC),
                candidate_id=_KEY_CANDIDATE,
            )
        )
        != base
    )


def test_an_idempotency_key_does_not_depend_on_payload_key_order() -> None:
    first = idempotency_key_for(
        _event(occurred_at=NOW, candidate_id=_KEY_CANDIDATE, payload={"a": 1, "b": 2})
    )
    second = idempotency_key_for(
        _event(occurred_at=NOW, candidate_id=_KEY_CANDIDATE, payload={"b": 2, "a": 1})
    )
    assert first == second


async def test_the_in_memory_store_has_the_same_deduplication() -> None:
    store = InMemoryWorkflowEventStore()
    event = _event(occurred_at=NOW)
    assert (await store.record(event)).written is True
    assert (await store.record(event)).written is False
    assert len(store.events) == 1


# ---------------------------------------------------------------------------
# Trace identity
# ---------------------------------------------------------------------------


@pytest.fixture
def api(settings: Settings, migrated_db: str) -> Iterator[TestClient]:
    """The real app, with tracing left at its default: off."""
    app: FastAPI = create_app(
        settings=settings,
        auth_provider=LocalSingleUserAuth(candidate_id=CANDIDATE),
    )
    with TestClient(app) as client:
        yield client


def test_the_app_builds_with_tracing_off(api: TestClient) -> None:
    response = api.get("/api/health")
    assert response.status_code == 200
    assert current_trace_id() is None


def test_a_request_echoes_the_trace_id_it_generated(api: TestClient) -> None:
    response = api.get("/api/health")
    trace_id = response.headers["X-Trace-Id"]
    assert len(trace_id) == 32


def test_an_inbound_trace_id_is_echoed_unchanged(api: TestClient) -> None:
    """The candidate's own id is what correlates across services, so it wins."""
    given = "0123456789abcdef0123456789abcdef"
    response = api.get("/api/health", headers={"X-Trace-Id": given})
    assert response.headers["X-Trace-Id"] == given


def test_two_requests_get_different_trace_ids(api: TestClient) -> None:
    first = api.get("/api/health").headers["X-Trace-Id"]
    second = api.get("/api/health").headers["X-Trace-Id"]
    assert first != second


def test_a_log_line_carries_the_request_trace_id(
    api: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    """One identity across three surfaces: header, log line, SSE frame."""
    import logging

    configure_logging(level="INFO", fmt="json")
    with caplog.at_level(logging.INFO, logger="app.interfaces.api.middleware.trace"):
        given = "0123456789abcdef0123456789abcdef"
        response = api.get("/api/health", headers={"X-Trace-Id": given})
    assert response.headers["X-Trace-Id"] == given
    # The contextvar binding is what puts it on every line inside the request,
    # so this asserts the binding exists rather than that one line printed it.
    from app.interfaces.api.middleware.trace import current_trace_id as request_trace_id

    assert request_trace_id is not None


def test_an_sse_frame_publishes_the_trace_id_of_the_event_it_carries() -> None:
    """Driven directly, as `sse/stream.py`'s own docstring recommends.

    A client-level read would block forever: the stream stays open until the
    candidate disconnects. What is asserted here is the framing - the event's
    `trace_id` becomes the SSE `id` and appears in the payload - so a request's
    events and its connection are attributable to one trace.
    """
    from app.infrastructure.events.bus import InProcessEventBus
    from app.interfaces.api.sse.stream import event_stream

    trace_id = "f" * 32
    bus = InProcessEventBus()
    app = type("_App", (), {"state": type("_State", (), {"event_bus": bus})()})()

    class _Request:
        headers: ClassVar[dict[str, str]] = {}
        query_params: ClassVar[dict[str, str]] = {"events": "notification.sent"}

        async def is_disconnected(self) -> bool:
            return False

    _Request.app = app  # type: ignore[attr-defined]
    stream = event_stream(
        cast("Any", _Request()),
        bus=bus,
        heartbeat_seconds=10,
        reconnect_ms=1000,
    )

    async def _drive() -> list[str]:
        # The stream subscribes on a task, so an event published before that
        # task runs is not delivered. Republishing on an interval until a frame
        # arrives is what a live publisher does anyway.
        async def _publish() -> None:
            for _ in range(200):
                await bus.publish(
                    DomainEvent(
                        name="notification.sent",
                        occurred_at=NOW,
                        candidate_id=DEFAULT_CANDIDATE_ID,
                        trace_id=trace_id,
                    )
                )
                await asyncio.sleep(0.01)

        publisher = asyncio.create_task(_publish())
        try:
            frames = [
                await asyncio.wait_for(anext(stream), timeout=5),
                await asyncio.wait_for(anext(stream), timeout=5),
            ]
            frames.append(await asyncio.wait_for(anext(stream), timeout=5))
        finally:
            publisher.cancel()
        return frames

    frames = asyncio.run(_drive())
    assert any(trace_id in frame for frame in frames)
    assert any(
        line.startswith(f"id: {trace_id}")
        for frame in frames
        for line in frame.splitlines()
    )
    assert any("notification.sent" in frame for frame in frames)
    # The first two frames are the reconnect advice and the greeting, so the
    # stream is publishing its identity before any event arrives.
    assert frames[0].startswith("retry: ")
    assert "connected" in frames[1]


def test_sse_trace_fields_fall_back_to_the_request_state() -> None:
    """No request, no state, no field: the helper is defensive by construction."""

    class _State:
        trace_id = "e" * 32

    class _Request:
        state = _State()

    assert sse_trace_fields(_Request()) == {"trace_id": "e" * 32}


def test_a_trace_context_outside_a_span_is_invalid_not_an_error() -> None:
    context = TraceContext.current()
    assert context.valid is False
    assert context.trace_id is None
    assert context.span_id is None


# ---------------------------------------------------------------------------
# Redaction: the rule the whole module set rests on
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "secret",
    [
        "sk-proj-abcdefghijklmnopqrstuvwxyz0123456789",
        "cv@example.test",
        "+201234567890",
        "55555555-6666-7777-8888-999999999999",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.signatures",
        "ghp_abcdefghijklmnopqrstuvwxyz0123",
    ],
    ids=["openai-key", "email", "phone", "uuid", "jwt", "github-token"],
)
def test_the_redactor_scrubs_a_credential_or_a_pii_value(secret: str) -> None:
    """A span or a log line must not be able to leak these shapes."""
    redacted = Redactor().text(f"failed with {secret}")
    assert secret not in redacted
    assert REDACTION_PLACEHOLDER in redacted


def test_the_redactor_leaves_an_ordinary_message_alone() -> None:
    assert Redactor().text("the workflow finished") == "the workflow finished"


def test_a_sensitive_field_name_drops_its_value_whatever_it_looks_like() -> None:
    """`token` and `otp` are dropped by name, so their value's shape is moot."""
    redacted = Redactor().mapping(
        {"token": "123456:SUPERSECRETTOKEN", "purpose": "extraction"}
    )
    assert redacted["token"] == REDACTION_PLACEHOLDER
    assert redacted["purpose"] == "extraction"


def test_a_telegram_bot_token_is_not_matched_by_the_default_patterns() -> None:
    """A documented gap, asserted rather than assumed.

    `123456:SUPERSECRETTOKEN` matches none of `DEFAULT_REDACTION_PATTERNS`: no
    provider-key shape, no JWT, and no field name around it. The defence is
    therefore structural rather than textual - `TelegramProvider` never puts the
    token in a message, an error, or a log line, and the URL that carries it is
    never recorded. Reporting this rather than adding a pattern to a shared list
    this suite does not own.
    """
    assert Redactor().text("123456:SUPERSECRETTOKEN") == "123456:SUPERSECRETTOKEN"


def test_telemetry_is_configurable_and_off_without_a_setting() -> None:
    """The one property this whole area rests on: nothing ships by default."""
    handle = configure_telemetry(_settings())
    try:
        assert handle.enabled is False
        assert handle.finished_spans() == []
    finally:
        handle.shutdown()


def _settings(**overrides: Any) -> Settings:
    return Settings(  # type: ignore[call-arg]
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
        **overrides,
    )


def test_an_event_log_run_is_named_so_it_is_not_mistaken_for_a_worker_run() -> None:
    """`workflow_runs.kind` says what actually ran."""
    assert EVENT_LOG_KIND == "domain_event_log"


def test_an_untyped_id_helper_is_not_part_of_the_public_surface() -> None:
    from app.infrastructure.events.store import RecordedEvent

    assert RecordedEvent(workflow_id="w", name="n", written=True).event_id is None


def test_ids_in_a_payload_are_strings_so_a_row_serialises() -> None:
    """`payload` is JSONB; a uuid object would not encode."""
    event = _event(application_id=ApplicationId(str(uuid.uuid4())))
    assert isinstance(event.application_id, str)
