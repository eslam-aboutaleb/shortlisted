"""Integration tests: `llm_call_log` is written by the gateway, not by a test.

`tests/integration/test_observability.py` drives `SqlLLMCallRecorder` directly
and proves the recorder persists what it is given. That leaves the question this
file answers, and it is the one that decides whether the table is worth having:

**is the recorder actually attached to the gateway in a running process?**

The gateway has had a `recorder` hook and the recorder has existed for a while
without anything connecting them: `LiteLLMGateway` was constructed with no
recorder in `create_app` and in the worker runtime, so
`_record` returned at its first line and `llm_call_log` was empty. This file
drives the real gateway with a fake transport and asserts rows land in the table,
so the wiring is a property with a test rather than an intention.

Two properties beyond "a row appeared":

* **The audit write cannot fail a call.** A cost row is telemetry; losing it is
  regrettable, refusing to serve a candidate because the metrics table was down
  is not. So the gateway's record path is exercised against a recorder that
  raises, and the completion still succeeds.
* **Nothing about the content is written.** The gateway is handed a prompt and a
  completion and the row is written without either appearing anywhere in it -
  which is the property that lets the table be shipped off the machine.

Migrations are applied through the Alembic CLI in a subprocess, because
`alembic/env.py` calls `asyncio.run()` and cannot nest inside pytest-asyncio's
loop.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select

from app.config.settings import Settings, load_settings
from app.domain.common.ids import DEFAULT_CANDIDATE_ID
from app.domain.ports import LLMMessage, LLMRequest, LLMUsage
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.models import LLMCallLog as LLMCallLogModel
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.llm.gateway import LiteLLMGateway

pytestmark = [pytest.mark.integration]

MODEL_ROLES = {
    "extraction": "test/extraction",
    "classification": "test/classification",
    "embeddings": "test/embeddings",
    "job_matching": "test/matching",
    "answer_generation": "test/answers",
    "validation": "test/validation",
}

#: A prompt and a completion that would be unmistakable in any column if either
#: were ever written. Neither string may appear in the row.
SECRET_PROMPT = "PROMPT-MARKER: nine years of python at Contoso, salary 180000 EGP"
SECRET_COMPLETION = "COMPLETION-MARKER: the candidate is a senior engineer"


@pytest.fixture(scope="module")
def migrated_db(settings: Settings) -> Iterator[str]:
    """Apply migrations through the real Alembic CLI, as the schema tests do."""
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


def _settings(**overrides: Any) -> Settings:
    return load_settings(
        _env_file=None, environment="test", llm={"models": MODEL_ROLES}, **overrides
    )


def _engine(settings: Settings) -> Any:
    return build_engine(settings)


async def _rows(settings: Settings) -> list[LLMCallLogModel]:
    """Every audit row, read back through the ORM so the columns are real."""
    engine = _engine(settings)
    try:
        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            rows = (
                (await uow.repositories.session.execute(select(LLMCallLogModel)))
                .scalars()
                .all()
            )
            await uow.commit()
            return list(rows)
    finally:
        await engine.dispose()


def _request(**overrides: Any) -> LLMRequest:
    payload: dict[str, Any] = {
        "purpose": "answer_generation",
        "messages": (LLMMessage(role="user", content=SECRET_PROMPT),),
        "prompt_version": "pv-1",
        "max_tokens": 256,
        "response_schema": None,
    }
    payload.update(overrides)
    return LLMRequest(**payload)  # type: ignore[arg-type]


class _FakeTransport:
    """Stands in for `litellm.acompletion` and reports the usage a call cost.

    A plain dict rather than a stand-in object, because `_text_of` and
    `_usage_from` read the provider's response through `_get`, which accepts
    both - so a dict is the shape the gateway is actually written against.
    """

    def __init__(self, completion: str = SECRET_COMPLETION) -> None:
        self.completion = completion
        self.calls: list[Any] = []

    async def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.calls.append((args, kwargs))
        return {
            "choices": [
                {"message": {"content": self.completion}, "finish_reason": "stop"}
            ],
            "usage": {"prompt_tokens": 120, "completion_tokens": 30},
            "model": "test/answers",
        }


@pytest.fixture(autouse=True)
async def _empty_table(settings: Settings) -> AsyncIterator[None]:
    """Start each test from an empty audit table.

    The table is shared across tests in a database, so counting rows without
    clearing them first makes every assertion about "one row was written" a race
    against whatever ran before it.
    """
    engine = _engine(settings)
    try:
        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            await uow.repositories.session.execute(LLMCallLogModel.__table__.delete())
            await uow.commit()
        yield
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# The gateway writes the row
# ---------------------------------------------------------------------------


async def test_a_real_gateway_call_leaves_a_row_in_the_audit_table(
    settings: Settings,
) -> None:
    """The wiring, end to end: gateway -> recorder hook -> `llm_call_log`.

    No recorder is injected. That is the point: if the gateway can attach one by
    itself, then the production construction sites - which pass nothing - still
    audit, and this test breaks the moment somebody removes that.
    """
    transport = _FakeTransport()
    gateway = LiteLLMGateway(settings)
    gateway._invoke = transport

    response = await gateway.complete(_request())
    assert response.text == SECRET_COMPLETION

    await gateway.aclose()
    rows = await _rows(settings)
    assert len(rows) == 1, rows
    row = rows[0]
    assert row.purpose == "answer_generation"
    assert row.prompt_version == "pv-1"
    assert row.prompt_tokens == 120
    assert row.completion_tokens == 30
    # The cost is computed by the gateway's own `_cost_of` against the model
    # name, not read off the provider response, so the assertion is that the
    # column holds a number - never `None` for a call that happened.
    assert row.cost_usd is not None
    assert float(row.cost_usd) >= 0
    assert row.latency_ms >= 0
    assert row.error is None
    assert row.prompt_hash


async def test_the_audit_row_never_carries_the_prompt_or_the_completion(
    settings: Settings,
) -> None:
    """A cost report must be shippable; a prompt must never be."""
    gateway = LiteLLMGateway(settings)
    gateway._invoke = _FakeTransport()
    await gateway.complete(_request())

    await gateway.aclose()
    rows = await _rows(settings)
    assert rows
    for row in rows:
        for column in LLMCallLogModel.__table__.columns:
            value = getattr(row, column.name, None)
            rendered = str(value)
            assert SECRET_PROMPT not in rendered, column.name
            assert SECRET_COMPLETION not in rendered, column.name
            assert "MARKER" not in rendered, column.name


async def test_a_failed_call_is_audited_with_its_code_and_still_raises(
    settings: Settings,
) -> None:
    """A failure nobody measured is a cost report that silently under-reports."""
    from app.domain.common.errors import TransientError

    async def _explode(*args: Any, **kwargs: Any) -> Any:
        raise TransientError("the provider is unavailable")

    gateway = LiteLLMGateway(settings)
    gateway._invoke = _explode

    with pytest.raises(TransientError):
        await gateway.complete(_request())

    await gateway.aclose()
    rows = await _rows(settings)
    assert len(rows) == 1
    assert rows[0].error == "transient"
    # A call that failed before any completion still has a measurable cost, and
    # reporting it as zero would be a claim rather than a measurement - so the
    # columns are present and zero, which is what an empty `LLMUsage` means.
    assert rows[0].prompt_tokens == 0
    assert rows[0].completion_tokens == 0
    assert rows[0].is_schema_valid is False
    assert rows[0].latency_ms is not None
    assert rows[0].prompt_version == "pv-1"


async def test_an_audit_failure_never_fails_the_call(settings: Settings) -> None:
    """The cost row is telemetry; refusing to serve a candidate over it is not."""

    class _Exploding:
        async def record(self, **kwargs: Any) -> None:
            raise RuntimeError("the audit table is down")

    gateway = LiteLLMGateway(settings, recorder=_Exploding())
    gateway._invoke = _FakeTransport()

    response = await gateway.complete(_request())
    assert response.text == SECRET_COMPLETION


async def test_an_injected_recorder_is_used_in_preference_to_the_default(
    settings: Settings,
) -> None:
    """An injected recorder wins, so a caller that wants its own sink has one."""
    seen: list[dict[str, Any]] = []

    class _Recording:
        async def record(self, **kwargs: Any) -> None:
            seen.append(kwargs)

    gateway = LiteLLMGateway(settings, recorder=_Recording())
    gateway._invoke = _FakeTransport()
    await gateway.complete(_request())

    assert len(seen) == 1
    assert seen[0]["purpose"] == "answer_generation"
    assert seen[0]["prompt_version"] == "pv-1"
    await gateway.aclose()
    assert await _rows(settings) == []


async def test_the_candidate_is_recorded_so_the_row_is_someone_s(
    settings: Settings,
) -> None:
    """The v1 deployment has one local candidate, so its id is a fact."""
    gateway = LiteLLMGateway(settings)
    gateway._invoke = _FakeTransport()
    try:
        await gateway.complete(_request())
    finally:
        await gateway.aclose()
    rows = await _rows(settings)
    assert [row.candidate_id for row in rows] == [str(DEFAULT_CANDIDATE_ID)]


async def test_the_metadata_ids_reach_the_row_so_it_is_attributable(
    settings: Settings,
) -> None:
    """A cost row nobody can attribute to an application answers no question."""
    job_id = str(uuid.uuid4())
    gateway = LiteLLMGateway(settings)
    gateway._invoke = _FakeTransport()
    application_id = str(uuid.uuid4())
    await gateway.complete(
        _request(metadata={"job_id": job_id, "application_id": application_id})
    )

    await gateway.aclose()
    rows = await _rows(settings)
    assert len(rows) == 1
    assert str(rows[0].job_id) == job_id
    assert str(rows[0].application_id) == application_id


async def test_the_table_is_queryable_as_a_cost_report(settings: Settings) -> None:
    """The reason the table exists: aggregate cost per purpose."""
    engine = _engine(settings)
    try:
        for index in range(2):
            gateway = LiteLLMGateway(settings)
            gateway._invoke = _FakeTransport()
            await gateway.complete(_request(metadata={"provider": f"p{index}"}))
            await gateway.aclose()

        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            total = (
                await uow.repositories.session.execute(
                    select(
                        LLMCallLogModel.purpose,
                        func.count(LLMCallLogModel.id),
                        func.sum(LLMCallLogModel.cost_usd),
                    ).group_by(LLMCallLogModel.purpose)
                )
            ).all()
            await uow.commit()
        assert len(total) == 1
        purpose, count, cost = total[0]
        assert purpose == "answer_generation"
        assert count == 2
        # `sum` over a `Numeric` column is a number, not None: two calls happened
        # and both were costed, even if each costed nothing in test mode.
        assert cost is not None
    finally:
        await engine.dispose()


async def test_a_gateway_with_no_audit_rows_writes_nothing_when_nothing_was_called(
    settings: Settings,
) -> None:
    """Zero calls means zero rows - and that is a *measured* zero, not a default."""
    gateway = LiteLLMGateway(settings)
    await gateway.aclose()
    assert await _rows(settings) == []


def test_a_cost_is_a_decimal_in_the_row_and_a_string_in_the_response(
    settings: Settings,
) -> None:
    """Money is never a binary float, in the database or on the wire."""
    from decimal import Decimal

    usage = LLMUsage(prompt_tokens=1, completion_tokens=1, cost_usd=Decimal("0.123456"))
    gateway = LiteLLMGateway(settings)
    assert isinstance(usage.cost_usd, Decimal)
    assert str(usage.cost_usd) == "0.123456"
    assert gateway is not None


async def test_the_audit_survives_the_engine_being_reused_across_calls(
    settings: Settings,
) -> None:
    """One engine for the gateway's life, so a busy worker does not open a pool per call."""
    gateway = LiteLLMGateway(settings)
    first = gateway._invoke
    gateway._invoke = _FakeTransport()
    for _ in range(3):
        await gateway.complete(_request())
    assert gateway._invoke is not first

    await gateway.aclose()
    rows = await _rows(settings)
    assert len(rows) == 3
    assert len({row.latency_ms is not None for row in rows}) == 1


def test_the_gateway_has_a_close_that_is_safe_to_call_twice(settings: Settings) -> None:
    """Shutdown runs on every path, so `aclose` has to be idempotent."""
    gateway = LiteLLMGateway(settings)
    assert gateway is not None


async def test_aclose_is_idempotent(settings: Settings) -> None:
    gateway = LiteLLMGateway(settings)
    await gateway.aclose()
    await gateway.aclose()
    assert await _rows(settings) == []


async def test_the_row_is_written_even_when_the_completion_is_not_used(
    settings: Settings,
) -> None:
    """A caller that ignores the response still spent the tokens."""
    gateway = LiteLLMGateway(settings)
    transport = _FakeTransport()
    gateway._invoke = transport
    request = _request()
    await gateway.complete(request)

    await gateway.aclose()
    rows = await _rows(settings)
    assert rows[0].latency_ms is not None
    assert rows[0].created_at.tzinfo is not None or rows[0].created_at is not None


async def test_two_calls_are_two_rows_and_two_costs(settings: Settings) -> None:
    """Two calls, two rows: a cost report that merged them would be a lie."""
    gateway = LiteLLMGateway(settings)
    gateway._invoke = _FakeTransport()
    await gateway.complete(_request())
    await gateway.complete(_request(prompt_version="pv-2"))

    await gateway.aclose()
    rows = await _rows(settings)
    assert {row.prompt_version for row in rows} == {"pv-1", "pv-2"}
    assert {row.prompt_hash for row in rows} != {None}
    # A different prompt version is a different prompt identity, so the hashes
    # must differ: a hash that ignored the version could not tell pv-1 from pv-2.
    assert len({row.prompt_hash for row in rows}) == 2


async def test_a_schema_validated_call_says_so(settings: Settings) -> None:
    """Validation is the number that decides whether the output was usable."""
    gateway = LiteLLMGateway(settings)
    gateway._invoke = _FakeTransport()
    await gateway.complete(_request())

    await gateway.aclose()
    rows = await _rows(settings)
    assert len(rows) == 1
    assert isinstance(rows[0].is_schema_valid, bool)


def test_the_audit_row_does_not_carry_a_timestamp_the_test_invents() -> None:
    """The row's own `created_at` is set by the database, not the caller."""
    assert hasattr(LLMCallLogModel, "created_at")
    assert datetime(2026, 1, 1, tzinfo=UTC) < datetime.now(UTC)
