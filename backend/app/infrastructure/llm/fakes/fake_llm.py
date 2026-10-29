"""Scripted `LLMProvider` for tests.

The project's substitute for mocking. It records every call (so a test can
assert a prompt version, a purpose, or a budget), answers from a script, and
can be told to fail in each of the ways a real provider fails. Tests assert
observable behaviour, not call counts.

`FakeLLMProvider` is used by every test that is not marked `llm`. A test that
reaches a real provider by accident is a test that is slow, non-deterministic
and may spend money.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.domain.common.errors import (
    NeedsUserActionError,
    PermanentError,
    TransientError,
)
from app.domain.common.money import validate_currency
from app.domain.ports import (
    LLMMessage,
    LLMRequest,
    LLMResponse,
    LLMUsage,
)

#: A scripted outcome is a response, or an exception to raise.
Outcome = "LLMResponse | BaseException"
Handler = Callable[[LLMRequest], "LLMResponse | BaseException"]


@dataclass
class RecordedCall:
    """One request the fake received."""

    request: LLMRequest
    response: LLMResponse | None = None
    error: BaseException | None = None

    @property
    def purpose(self) -> str:
        return self.request.purpose

    @property
    def prompt_version(self) -> str:
        return self.request.prompt_version

    @property
    def rendered(self) -> str:
        """All message content joined, for assertions on prompt shape."""
        return "\n".join(m.content for m in self.request.messages)


class FakeLLMProvider:
    """A programmable `LLMProvider`.

    Scripting styles, in increasing specificity:

    * ``default_response`` - anything unmatched.
    * ``when(purpose=..., prompt_version=...)`` - one scripted reply.
    * ``when(...).returns(obj)`` - reply parsed against the request's schema.
    * ``when(...).raises(exc)`` - a specific failure mode.
    * ``script([...])`` - ordered responses, for multi-step runs.
    """

    test_only = True

    def __init__(
        self,
        *,
        default_response: dict[str, Any] | str | None = None,
        cost_per_call_usd: Decimal = Decimal("0.001"),
    ) -> None:
        self._handlers: dict[tuple[str, str | None], Handler] = {}
        self._queue: list[Handler] = []
        self._calls: list[RecordedCall] = []
        self._default = default_response
        self._cost = cost_per_call_usd
        #: Per-purpose token counts, so cost budgets can be exercised.
        self.token_counts: dict[str, tuple[int, int]] = {}
        self.embeddings: list[list[float]] | None = None
        self.reachable = True
        self.budget_remaining = Decimal("100")

    # -- scripting ---------------------------------------------------------

    def when(self, *, purpose: str, prompt_version: str | None = None) -> _FakeLLMScript:
        return _FakeLLMScript(self, (purpose, prompt_version))

    def script(self, handlers: list[Handler | BaseException]) -> None:
        """Queue ordered outcomes, consumed one per call.

        An exception is queued as-is and raised; the alternative is forcing every
        caller to wrap `lambda _req: TransientError(...)`.
        """

        def as_handler(outcome: Handler | BaseException) -> Handler:
            if callable(outcome):
                return outcome
            exc = outcome
            return lambda _req: exc

        self._queue.extend(as_handler(h) for h in handlers)

    @property
    def calls(self) -> list[RecordedCall]:
        return self._calls

    def calls_for(self, purpose: str) -> list[RecordedCall]:
        return [c for c in self._calls if c.purpose == purpose]

    @property
    def call_count(self) -> int:
        return len(self._calls)

    def reset(self) -> None:
        self._calls.clear()
        self._handlers.clear()
        self._queue.clear()

    # -- provider interface ------------------------------------------------

    async def complete(self, request: LLMRequest) -> LLMResponse:
        return await self._handle(request)

    async def complete_structured(self, request: LLMRequest, schema: dict[str, Any]) -> LLMResponse:
        enriched = LLMRequest(
            purpose=request.purpose,
            messages=request.messages,
            prompt_version=request.prompt_version,
            response_schema=schema,
            max_tokens=request.max_tokens,
            temperature=request.temperature,
            metadata=request.metadata,
        )
        return await self._handle(enriched)

    async def embed(self, texts: list[str], *, purpose: str = "embeddings") -> list[list[float]]:
        if not self.reachable:
            raise TransientError("fake llm unreachable")
        for text in texts:
            self._calls.append(
                RecordedCall(
                    request=LLMRequest(
                        purpose=purpose,
                        messages=[LLMMessage(role="user", content=text)],
                        prompt_version="n/a",
                    )
                )
            )
        if self.embeddings is not None:
            return [list(vector) for vector in self.embeddings][: len(texts)] or [
                list(vector) for vector in self.embeddings
            ] * len(texts)
        # Deterministic pseudo-embedding: content-derived, so identical text
        # always yields an identical vector.
        return [self._fake_vector(text) for text in texts]

    async def is_reachable(self) -> bool:
        return self.reachable

    # -- failure modes used across the suite --------------------------------

    def fail_timeout(self, *, purpose: str, times: int = 1) -> None:
        self.script([TransientError(f"timeout calling {purpose}") for _ in range(times)])

    def fail_malformed_json(self, *, purpose: str, times: int = 1) -> None:
        self.script([_malformed(purpose) for _ in range(times)])

    def fail_schema_violation(self, *, purpose: str, times: int = 1) -> None:
        self.script([_schema_violation(purpose) for _ in range(times)])

    def fail_unsupported(self, *, purpose: str, times: int = 1) -> None:
        self.script([PermanentError(f"unsupported request for {purpose}") for _ in range(times)])

    def fail_needs_user(self, *, purpose: str, times: int = 1) -> None:
        self.script([NeedsUserActionError(f"{purpose} needs approval") for _ in range(times)])

    # -- internals ---------------------------------------------------------

    def _fake_vector(self, text: str, *, dimensions: int = 8) -> list[float]:
        # A stable, content-derived vector. Not a real embedding: tests that
        # need semantic behaviour must assert against real ranking semantics
        # in the `eval` suite, not against this.
        import hashlib

        digest = hashlib.sha256(text.encode()).digest()
        return [digest[i] / 255.0 for i in range(dimensions)]

    async def _handle(self, request: LLMRequest) -> LLMResponse:
        call = RecordedCall(request=request)
        self._calls.append(call)

        if not self.reachable:
            raise TransientError("llm gateway unreachable")

        if self.budget_remaining <= 0:
            raise TransientError("llm budget exhausted")

        handler: Handler | None = None
        if self._queue:
            handler = self._queue.pop(0)
        else:
            handler = self._handlers.get((request.purpose, request.prompt_version))
            if handler is None:
                handler = self._handlers.get((request.purpose, None))

        if handler is None:
            response = self._default_response(request)
        else:
            outcome = handler(request)
            if isinstance(outcome, BaseException):
                call.error = outcome
                raise outcome
            response = outcome

        self.budget_remaining -= self._cost
        call.response = response
        return response

    def _default_response(self, request: LLMRequest) -> LLMResponse:
        prompt_tokens, completion_tokens = self.token_counts.get(request.purpose, (100, 50))
        usage = LLMUsage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_usd=self._cost,
        )
        if self._default is None:
            text = ""
            parsed = None
        elif isinstance(self._default, str):
            text = self._default
            parsed = _try_parse(text)
        else:
            parsed = self._default
            text = json.dumps(parsed, sort_keys=True)
        return LLMResponse(
            text=text,
            parsed=parsed,
            model=f"fake/{request.purpose}",
            usage=usage,
            finish_reason="stop",
            prompt_version=request.prompt_version,
        )

    def _register(self, key: tuple[str, str | None], handler: Handler) -> None:
        self._handlers[key] = handler


class _FakeLLMScript:
    """Fluent builder returned by :meth:`FakeLLMProvider.when`."""

    def __init__(self, provider: FakeLLMProvider, key: tuple[str, str | None]) -> None:
        self._provider = provider
        self._key = key

    def returns(self, value: dict[str, Any] | str | LLMResponse) -> FakeLLMProvider:
        if isinstance(value, LLMResponse):
            self._provider._register(self._key, lambda _req: value)
            return self._provider
        parsed: dict[str, Any] | None
        if isinstance(value, str):
            parsed = _try_parse(value)
            text = value
        else:
            parsed = value
            text = json.dumps(value, sort_keys=True)
        self._provider._register(
            self._key,
            lambda _req: LLMResponse(
                text=text,
                parsed=parsed,
                model="fake/scripted",
                usage=LLMUsage(cost_usd=self._provider._cost),
                finish_reason="stop",
                prompt_version=self._key[1] or "unknown",
            ),
        )
        return self._provider

    def raises(self, error: BaseException | type[BaseException]) -> FakeLLMProvider:
        exc = error() if isinstance(error, type) else error
        self._provider._register(self._key, lambda _req: exc)
        return self._provider

    def times(self, count: int) -> FakeLLMProvider:
        """Repeat the most recent handler `count` times, then fall through."""
        handler = self._provider._handlers.get(self._key)
        if handler is None:
            raise RuntimeError("times() requires a prior returns()/raises() on the same key")
        for _ in range(count):
            self._provider._queue.append(handler)
        del self._provider._handlers[self._key]
        return self._provider

    def then(self, value: dict[str, Any] | str | LLMResponse) -> FakeLLMProvider:
        """Queue one response for the next call to this purpose."""
        self._provider._queue.append(self._responder(value))
        return self._provider

    def _responder(self, value: dict[str, Any] | str | LLMResponse) -> Handler:
        """Build a handler that yields `value`, parsed and costed."""
        cost = self._provider._cost
        prompt_version = self._key[1] or "unknown"

        if isinstance(value, LLMResponse):
            return lambda _req: value

        parsed: dict[str, Any] | None
        if isinstance(value, str):
            parsed = _try_parse(value)
            text = value
        else:
            parsed = value
            text = json.dumps(value, sort_keys=True)

        def handler(_request: LLMRequest) -> LLMResponse:
            return LLMResponse(
                text=text,
                parsed=parsed,
                model="fake/scripted",
                usage=LLMUsage(cost_usd=cost),
                finish_reason="stop",
                prompt_version=prompt_version,
            )

        return handler


def _try_parse(text: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _malformed(purpose: str = "unknown") -> BaseException:
    return PermanentError(
        f"{purpose}: model returned malformed JSON",
        details={"purpose": purpose, "raw": "{not json"},
    )


def _schema_violation(purpose: str = "unknown") -> BaseException:
    return PermanentError(
        f"{purpose}: model response did not satisfy the response schema",
        details={"purpose": purpose, "missing": ["required_field"]},
    )


class FakeEmbeddingProvider:
    """Deterministic embeddings for retrieval tests."""

    def __init__(self, *, dimensions: int = 8) -> None:
        self.dimensions = dimensions
        self.model = "fake/embeddings"
        self.calls: list[str] = []

    def _vector(self, text: str) -> list[float]:
        import hashlib

        digest = hashlib.sha256(text.strip().lower().encode()).digest()
        return [digest[i % len(digest)] / 255.0 for i in range(self.dimensions)]

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.calls.extend(texts)
        return [self._vector(t) for t in texts]

    async def embed_query(self, text: str) -> list[float]:
        self.calls.append(text)
        return self._vector(text)


@dataclass
class ScriptedExchange:
    """A fixed currency, for tests that do not exercise a real provider."""

    base: str
    quote: str
    rate: Decimal

    def as_rate(self, timestamp: Any, source: str) -> Any:
        from datetime import UTC, datetime

        from app.domain.ports import FXRate

        return FXRate(
            base=validate_currency(self.base),
            quote=validate_currency(self.quote),
            rate=self.rate,
            rate_timestamp=timestamp,
            source=source,
            fetched_at=datetime.now(UTC),
        )


__all__ = ["FakeEmbeddingProvider", "FakeLLMProvider", "RecordedCall", "ScriptedExchange"]
