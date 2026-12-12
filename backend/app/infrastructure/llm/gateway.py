"""LiteLLM gateway: the single door to every model.

Nothing else in the codebase names a provider. Agents declare a *purpose*
(`extraction`, `job_matching`, ...) and the gateway resolves that role to a
model. Two consequences that matter:

* **A validation failure never triggers provider fallback.** A schema violation
  means the model produced something unusable; silently asking a different model
  hides the bug and can produce a differently-shaped answer that slips past the
  claim->evidence check. Fallback is reserved for transport-level failure.
* **Every call is budgeted and logged** with its prompt version, so a run's cost
  and provenance are both reconstructable.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import re
import time
import uuid
from decimal import Decimal
from typing import Any

from app.application.llm_scope import current_budget_scope
from app.config.settings import Settings
from app.domain.common.errors import BlockedError, PermanentError, TransientError, UnknownError
from app.domain.llm_budget import BudgetLedger, BudgetScope, PriceUnknown
from app.domain.ports import LLMMessage, LLMRequest, LLMResponse, LLMUsage
from app.infrastructure.observability import metrics


def _cost_of(model: str, prompt_tokens: int, completion_tokens: int) -> Decimal:
    from app.infrastructure.llm.budget import price_for

    return price_for(model, {}).quote(model, prompt_tokens, completion_tokens).maximum


class LiteLLMGateway:
    """`LLMProvider` backed by LiteLLM."""

    def __init__(
        self,
        settings: Settings,
        *,
        redactor: Any | None = None,
        recorder: Any | None = None,
        budget_ledger: BudgetLedger | None = None,
        budget_scope: BudgetScope | None = None,
    ) -> None:
        self._settings = settings
        self._redactor = redactor
        self._recorder = recorder
        #: Built on first use, not here: constructing a database engine at
        #: import-adjacent time would open a connection pool for a gateway that
        #: may never be asked for anything.
        self._audit: _AuditSink | None = None
        self._budget_ledger = budget_ledger
        self._explicit_scope = budget_scope
        self._budget_engine: Any = None

    async def aclose(self) -> None:
        """Release the audit engine this gateway opened.

        Called from the application shutdown hook. Idempotent, and safe on a
        gateway that never recorded anything - a shutdown path runs on every
        exit, including the ones where nothing was ever asked of this object.
        """
        sink = self._audit
        self._audit = None
        if sink is not None:
            await sink.aclose()
        if self._budget_engine is not None:
            await self._budget_engine.dispose()
            self._budget_engine = None

    # -- public interface --------------------------------------------------

    async def complete(self, request: LLMRequest) -> LLMResponse:
        model = self._settings.llm.model_for(request.purpose)
        messages = self._prepare(request)

        started = time.perf_counter()
        try:
            raw = await self._invoke(model, messages, request)
        except (TransientError, PermanentError, BlockedError) as exc:
            # The attempt is audited before it is re-raised. A failed call is the
            # one a cost report most needs: an unanswered prompt still costs
            # tokens, and a failure nobody measured is a failure the report
            # cannot explain. The row carries the taxonomy code, never the
            # message, which can quote a provider response.
            latency = time.perf_counter() - started
            metrics.LLM_CALLS.labels(purpose=request.purpose, outcome="error").inc()
            await self._record(
                request,
                model=model,
                usage=LLMUsage(cost_usd=None),
                latency=latency,
                schema_valid=False,
                error=exc,
            )
            raise
        except Exception as exc:
            latency = time.perf_counter() - started
            metrics.LLM_CALLS.labels(purpose=request.purpose, outcome="error").inc()
            classified = _classify(exc, request)
            await self._record(
                request,
                model=model,
                usage=LLMUsage(cost_usd=None),
                latency=latency,
                schema_valid=False,
                error=classified,
            )
            raise classified from exc

        latency = time.perf_counter() - started
        usage = _usage_from(raw, model, self._settings.llm.prices)
        metrics.LLM_CALLS.labels(purpose=request.purpose, outcome="ok").inc()
        metrics.LLM_LATENCY.labels(purpose=request.purpose).observe(latency)
        metrics.LLM_TOKENS.labels(purpose=request.purpose, direction="prompt").inc(
            usage.prompt_tokens
        )
        metrics.LLM_TOKENS.labels(purpose=request.purpose, direction="completion").inc(
            usage.completion_tokens
        )
        if usage.cost_usd is not None:
            metrics.LLM_COST_USD.labels(purpose=request.purpose, model=model).inc(
                float(usage.cost_usd)
            )

        text = _text_of(raw)
        parsed = _parse(text)
        if parsed is None:
            # Not a fallback trigger: the model answered, just not as JSON.
            metrics.LLM_SCHEMA_INVALID.labels(purpose=request.purpose).inc()
        await self._record(
            request,
            model=model,
            usage=usage,
            latency=latency,
            schema_valid=parsed is not None,
            error=None,
        )
        return LLMResponse(
            text=text,
            parsed=parsed,
            model=model,
            usage=usage,
            finish_reason=str(_get(raw, "finish_reason") or "stop"),
            prompt_version=request.prompt_version,
        )

    async def complete_structured(self, request: LLMRequest, schema: dict[str, Any]) -> LLMResponse:
        """Complete and parse against `schema`.

        Raises `PermanentError` on a schema violation without trying another
        provider. See the module docstring.
        """
        import jsonschema

        try:
            jsonschema.Draft202012Validator.check_schema(schema)
        except jsonschema.SchemaError as exc:
            raise PermanentError("The requested response schema is invalid.") from exc
        response = await self.complete(
            LLMRequest(
                purpose=request.purpose,
                messages=list(request.messages),
                prompt_version=request.prompt_version,
                response_schema=schema,
                max_tokens=request.max_tokens,
                temperature=request.temperature,
                metadata=request.metadata,
            )
        )
        if response.parsed is None:
            metrics.LLM_SCHEMA_INVALID.labels(purpose=request.purpose).inc()
            raise PermanentError(
                f"{request.purpose}: model returned output that is not valid JSON",
                details={
                    "purpose": request.purpose,
                    "prompt_version": request.prompt_version,
                    "raw_excerpt": response.text[:200],
                },
            )
        missing = _missing_keys(response.parsed, schema)
        if missing:
            raise PermanentError(
                f"{request.purpose}: response is missing required keys: {sorted(missing)}",
                details={"purpose": request.purpose, "missing": sorted(missing)},
            )
        return response

    async def embed(self, texts: list[str], *, purpose: str = "embeddings") -> list[list[float]]:

        model = self._settings.llm.model_for(purpose)
        try:
            # The credential is passed exactly as `_invoke` passes it. Without
            # this, LiteLLM falls back to `OPENAI_API_KEY` in the process
            # environment, which this application never sets - the operator
            # configures `APP_LLM__API_KEY` - so embeddings were the one call
            # in the gateway that only worked when the environment happened to
            # carry a key the app had not been given.
            kwargs: dict[str, Any] = {
                "model": model,
                "input": texts,
                "num_retries": 0,
                "timeout": self._settings.llm.request_timeout_seconds,
            }
            if self._settings.llm.gateway_mode == "proxy":
                kwargs["base_url"] = self._settings.llm.proxy_url
            if self._settings.llm.api_key:
                kwargs["api_key"] = self._settings.llm.api_key
            response = await self._provider_call(
                kwargs,
                LLMRequest(purpose=purpose, messages=[], prompt_version="embeddings"),
                embedding=True,
            )
        except BlockedError:
            raise
        except Exception as exc:
            raise _classify(
                exc, LLMRequest(purpose=purpose, messages=[], prompt_version="n/a")
            ) from exc
        return [item["embedding"] for item in response.data]

    async def is_reachable(self) -> bool:
        return await check_llm_gateway(self._settings)

    # -- internals ---------------------------------------------------------

    def _prepare(self, request: LLMRequest) -> list[dict[str, Any]]:
        """Redact, then flatten to the provider's message shape.

        The redactor may hand back either the `LLMMessage` objects it was
        given or flattened dicts, so the shape is normalised here rather
        than assumed: indexing a dataclass as a dict is a `TypeError`, and
        it used to take the whole call - assistant, extraction, scoring -
        down with it whenever a redactor was configured.
        """
        redacted = (
            self._redactor.messages(request.messages)
            if self._redactor is not None
            else request.messages
        )
        prepared: list[dict[str, Any]] = []
        for message in redacted:
            if isinstance(message, dict):
                role = message.get("role")
                content = message.get("content", "")
            else:
                role = getattr(message, "role", None)
                content = getattr(message, "content", "")
            prepared.append({"role": role, "content": str(content)})
        return prepared

    async def _invoke(self, model: str, messages: list[dict[str, Any]], request: LLMRequest) -> Any:

        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "timeout": self._settings.llm.request_timeout_seconds,
            # Retries inside the SDK bypass reservations and can double charge
            # a timed-out call. Each deliberate attempt must pass our gate.
            "num_retries": 0,
            "temperature": (
                request.temperature
                if request.temperature is not None
                else self._settings.llm.temperature
            ),
        }
        if self._settings.llm.api_key:
            kwargs["api_key"] = self._settings.llm.api_key
        kwargs["max_tokens"] = request.max_tokens or self._settings.llm.max_output_tokens
        if request.response_schema is not None:
            kwargs["response_format"] = _structured_response_format(request)

        if self._settings.llm.gateway_mode == "proxy":
            kwargs["base_url"] = self._settings.llm.proxy_url
        try:
            return await self._provider_call(kwargs, request)
        except BlockedError:
            raise
        except Exception as exc:
            if "response_format" not in kwargs or not _rejects_schema_mode(exc):
                raise
            # Some OpenAI-compatible endpoints accept only `json_object`.
            # One retry on the weaker mode keeps the call working there: the
            # schema is lost, but a parseable answer beats a refused one, and
            # `complete_structured` still rejects a wrong shape downstream.
            kwargs["response_format"] = {"type": "json_object"}
            return await self._provider_call(kwargs, request, attempt="schema-fallback")

    def budget_ledger(self) -> BudgetLedger:
        if self._budget_ledger is None:
            from app.infrastructure.db.engine import build_engine
            from app.infrastructure.llm.budget import SqlBudgetLedger

            self._budget_engine = build_engine(self._settings)
            self._budget_ledger = SqlBudgetLedger(self._budget_engine, self._settings.llm.budget)
        return self._budget_ledger

    def _scope(self) -> BudgetScope:
        scope = current_budget_scope.get() or self._explicit_scope
        if scope is None:
            if self._settings.auth.provider != "local_single_user":
                raise BlockedError(
                    "A candidate-bound execution context is required.", rule="BUDGET_SCOPE_REQUIRED"
                )
            # Standalone local tasks share one conservative run until their
            # caller supplies a trusted run context; they cannot reset a cap
            # by omitting an identifier.
            scope = BudgetScope("local-candidate", "local-unscoped")
        return scope

    async def _provider_call(
        self,
        kwargs: dict[str, Any],
        request: LLMRequest,
        *,
        embedding: bool = False,
        attempt: str = "primary",
    ) -> Any:
        import litellm

        from app.infrastructure.llm.budget import price_for

        scope, ledger = self._scope(), self.budget_ledger()
        model = str(kwargs["model"])
        try:
            price = price_for(model, self._settings.llm.prices)
        except PriceUnknown as exc:
            await ledger.deny(scope, model, exc.code)
            raise
        # UTF-8 bytes plus protocol overhead provide a conservative input token
        # bound, including structured schemas. The output bound is sent to the
        # provider; no unlimited completion can escape the reserved quote.
        inputs = (
            len(
                json.dumps(
                    kwargs.get("input") if embedding else kwargs.get("messages"), ensure_ascii=False
                ).encode()
            )
            + 256
        )
        inputs += len(json.dumps(kwargs.get("response_format", {})).encode())
        outputs = 0 if embedding else int(kwargs["max_tokens"])
        if outputs <= 0 and not embedding:
            raise PermanentError("A positive model output limit is required.")
        quote = price.quote(model, inputs, outputs)
        identity = {
            "candidate": scope.candidate_id,
            "run": scope.run_id,
            "application": scope.application_id,
            "day": str(scope.day),
            "purpose": request.purpose,
            "version": request.prompt_version,
            "model": model,
            "messages": kwargs.get("messages"),
            "input": kwargs.get("input"),
            "format": kwargs.get("response_format"),
            "max_tokens": outputs,
        }
        digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        key = f"{request.metadata.get('idempotency_key') or digest}:{attempt}"
        reservation = await ledger.reserve(scope, quote, key)
        try:
            raw = await (
                litellm.aembedding(**kwargs) if embedding else litellm.acompletion(**kwargs)
            )
        except BaseException:
            # Cancellation and provider timeouts are ambiguous after dispatch.
            # Never refund a potentially accepted request or auto-retry it.
            await asyncio.shield(ledger.reconcile(reservation, None))
            raise
        usage = _get(raw, "usage")
        if usage is None or (
            _get(usage, "prompt_tokens") is None and _get(usage, "total_tokens") is None
        ):
            await ledger.reconcile(reservation, None)
            raise UnknownError("Provider usage is unknown; its reservation remains held.")
        actual = price.quote(
            model,
            int(_get(usage, "prompt_tokens") or _get(usage, "total_tokens") or 0),
            int(_get(usage, "completion_tokens") or 0),
        ).maximum
        await ledger.reconcile(reservation, actual)
        if actual > quote.maximum:
            raise BlockedError(
                "Provider usage exceeded its bounded quote; spending requires review.",
                rule="BUDGET_QUOTE_EXCEEDED",
            )
        return raw

    async def _record(
        self,
        request: LLMRequest,
        *,
        model: str,
        usage: LLMUsage,
        latency: float,
        schema_valid: bool,
        error: BaseException | str | None,
    ) -> None:
        recorder = self._recorder
        if recorder is None:
            recorder = await self._default_recorder()
        if recorder is None:
            return
        # The audit write is telemetry: a cost row nobody can read is a minor
        # loss, refusing to answer a candidate because the metrics table is
        # unreachable is not one. `SqlLLMCallRecorder.record` already swallows
        # its own failures, and this guards the case where building the sink
        # failed.
        with contextlib.suppress(Exception):
            await recorder.record(
                purpose=request.purpose,
                model=model,
                prompt_version=request.prompt_version,
                usage=usage,
                latency_ms=int(latency * 1000),
                schema_valid=schema_valid,
                error=error,
                metadata={
                    **request.metadata,
                    **(
                        {
                            "candidate_id": self._scope().candidate_id,
                            "workflow_id": self._scope().run_id or "",
                            **(
                                {"application_id": self._scope().application_id}
                                if self._scope().application_id
                                else {}
                            ),
                        }
                    ),
                },
            )

    async def _default_recorder(self) -> Any | None:
        """The gateway's own `llm_call_log` sink, opened on first use.

        Every production construction site - `create_app` and the worker runtime
        - passes no recorder, so without this the `recorder` hook the gateway has
        always carried would be dead code and `llm_call_log` would be empty.
        Attaching it here rather than at each call site means the table is
        written by default and an injected recorder still wins.

        Returns `None` when no database is configured, which is a legitimate
        state for a unit test: an un-audited call is a gap in reporting, not a
        reason to refuse the call.
        """
        if self._audit is not None:
            return self._audit
        url = getattr(getattr(self._settings, "database", None), "url", "")
        if not url:
            return None
        from app.infrastructure.observability.llm_call_log import SqlLLMCallRecorder

        self._audit = _AuditSink(self._settings, SqlLLMCallRecorder)
        return self._audit


class _AuditSink:
    """One engine for the gateway's life, writing one audit row per call.

    A sink rather than a bare recorder because the recorder is session-scoped and
    the gateway is a long-lived singleton: opening a pool per LLM call would be
    a cost the candidate pays in latency, and the sink keeps exactly one.
    """

    def __init__(self, settings: Settings, recorder_factory: Any) -> None:
        from app.infrastructure.db.engine import build_engine

        self._recorder_factory = recorder_factory
        self._engine = build_engine(settings)

    async def record(self, **kwargs: Any) -> Any:
        from app.infrastructure.db.uow import SqlAlchemyUnitOfWork

        async with SqlAlchemyUnitOfWork(engine=self._engine) as uow:
            repositories = uow.repositories
            assert repositories is not None  # published by `__aenter__`
            recorded = await self._recorder_factory(repositories.session).record(**kwargs)
            await uow.commit()
        return recorded

    async def aclose(self) -> None:
        await self._engine.dispose()


async def check_llm_gateway(settings: Settings) -> bool:
    """Reachability probe. Cheap, and never raises."""
    try:
        if settings.llm.gateway_mode == "codex":
            gateway = build_llm_gateway(settings)
            try:
                return bool(await gateway.is_reachable())
            finally:
                await gateway.aclose()
        if not settings.llm.api_key and settings.llm.gateway_mode != "proxy":
            return False
        gateway = LiteLLMGateway(settings)
        try:
            await gateway.complete(
                LLMRequest(
                    purpose="classification",
                    messages=[LLMMessage(role="user", content="ping")],
                    prompt_version="health-probe",
                    max_tokens=1,
                    metadata={"idempotency_key": str(uuid.uuid4())},
                )
            )
        finally:
            await gateway.aclose()
        return True
    except Exception:
        return False


def _classify(exc: Exception, request: LLMRequest) -> Exception:
    """Map a provider exception onto the error taxonomy."""
    name = type(exc).__name__
    message = str(exc)
    if any(
        token in name for token in ("Timeout", "RateLimit", "APIConnection", "ServiceUnavailable")
    ):
        return TransientError(f"{request.purpose}: provider unavailable ({name})")
    if any(token in name for token in ("BadRequest", "UnprocessableEntity", "ContentPolicy")):
        return PermanentError(f"{request.purpose}: provider rejected the request ({name})")
    if "context" in message.lower() and "token" in message.lower():
        return PermanentError(f"{request.purpose}: prompt exceeded the context window")
    return UnknownError(f"{request.purpose}: provider call failed ({name})")


def _structured_response_format(request: LLMRequest) -> dict[str, Any]:
    """The provider's schema-aware JSON mode for one request's schema.

    `json_object` only promises *parseable* JSON: the model is never shown
    the schema, so it answers with the shape it invented - and
    `complete_structured` then refuses a perfectly valid answer as
    "missing required keys". The schema-aware mode sends the very schema
    the caller validated against, which is what makes a structured call
    arrive in the shape the domain expects.

    `strict` stays `false` on purpose: the schemas in this app carry
    optional fields, and strict mode requires every property to be
    required. The gateway validates the result either way.
    """
    schema = dict(request.response_schema or {})
    name = re.sub(r"[^a-zA-Z0-9_-]", "-", request.purpose or "response")
    return {
        "type": "json_schema",
        "json_schema": {"name": name, "schema": schema, "strict": False},
    }


def _rejects_schema_mode(exc: BaseException) -> bool:
    """Whether `exc` is a provider refusing the schema-aware JSON mode."""
    text = str(exc).lower()
    return "response_format" in text or "json_schema" in text


def _get(raw: Any, key: str) -> Any:
    if isinstance(raw, dict):
        return raw.get(key)
    return getattr(raw, key, None)


def _text_of(raw: Any) -> str:
    choices = _get(raw, "choices") or []
    if not choices:
        return ""
    message = _get(choices[0], "message")
    return str(_get(message, "content") or "")


def _usage_from(
    raw: Any, model: str, overrides: dict[str, dict[str, Decimal | str]] | None = None
) -> LLMUsage:
    usage = _get(raw, "usage")
    prompt_tokens = int(_get(usage, "prompt_tokens") or 0)
    completion_tokens = int(_get(usage, "completion_tokens") or 0)
    from app.infrastructure.llm.budget import price_for

    return LLMUsage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cost_usd=(
            price_for(model, overrides or {}).quote(model, prompt_tokens, completion_tokens).maximum
            if usage is not None
            else None
        ),
    )


def _parse(text: str) -> dict[str, Any] | None:
    import json

    if not text:
        return None
    candidate = text.strip()
    # Models sometimes wrap JSON in a fenced block despite being asked not to.
    if candidate.startswith("```"):
        candidate = candidate.strip("`")
        if candidate.lower().startswith("json"):
            candidate = candidate[4:]
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _missing_keys(value: dict[str, Any], schema: dict[str, Any]) -> set[str]:
    """Top-level required keys, enough for the strict output schemas in use."""
    required = schema.get("required") or []
    properties = schema.get("properties") or {}
    return {
        key
        for key in required
        if key not in value
        or (key in properties and properties[key].get("type") == "string" and not value[key])
    }


__all__ = ["LiteLLMGateway", "check_llm_gateway"]


def build_llm_gateway(settings: Settings, **kwargs: Any) -> Any:
    """Choose the explicitly configured provider for API and worker compositions."""
    if settings.llm.gateway_mode == "codex":
        from app.infrastructure.llm.codex import CodexGateway

        return CodexGateway(settings, **kwargs)
    return LiteLLMGateway(settings, **kwargs)
