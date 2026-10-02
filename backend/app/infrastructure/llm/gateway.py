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

import time
from decimal import Decimal
from typing import Any

from app.config.settings import Settings
from app.domain.common.errors import PermanentError, TransientError, UnknownError
from app.domain.ports import LLMRequest, LLMResponse, LLMUsage
from app.infrastructure.observability import metrics


def _cost_of(model: str, prompt_tokens: int, completion_tokens: int) -> Decimal:
    """Best-effort cost from LiteLLM's model map, defaulting to zero.

    A missing price must not fail a call; it is visible instead, through the
    `llm_call_log` row whose cost is then zero.
    """
    try:
        import litellm

        return Decimal(
            str(
                litellm.completion_cost(
                    model=model,
                    messages=[{"role": "user", "content": ""}],
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                )
            )
        )
    except Exception:
        return Decimal("0")


class LiteLLMGateway:
    """`LLMProvider` backed by LiteLLM."""

    def __init__(
        self,
        settings: Settings,
        *,
        redactor: Any | None = None,
        recorder: Any | None = None,
    ) -> None:
        self._settings = settings
        self._redactor = redactor
        self._recorder = recorder

    # -- public interface --------------------------------------------------

    async def complete(self, request: LLMRequest) -> LLMResponse:
        model = self._settings.llm.model_for(request.purpose)
        messages = self._prepare(request)

        started = time.perf_counter()
        try:
            raw = await self._invoke(model, messages, request)
        except (TransientError, PermanentError):
            metrics.LLM_CALLS.labels(purpose=request.purpose, outcome="error").inc()
            raise
        except Exception as exc:
            metrics.LLM_CALLS.labels(purpose=request.purpose, outcome="error").inc()
            raise _classify(exc, request) from exc

        latency = time.perf_counter() - started
        usage = _usage_from(raw, model)
        metrics.LLM_CALLS.labels(purpose=request.purpose, outcome="ok").inc()
        metrics.LLM_LATENCY.labels(purpose=request.purpose).observe(latency)
        metrics.LLM_TOKENS.labels(purpose=request.purpose, direction="prompt").inc(
            usage.prompt_tokens
        )
        metrics.LLM_TOKENS.labels(purpose=request.purpose, direction="completion").inc(
            usage.completion_tokens
        )
        metrics.LLM_COST_USD.labels(purpose=request.purpose, model=model).inc(float(usage.cost_usd))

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
        import litellm

        model = self._settings.llm.model_for(purpose)
        try:
            response = await litellm.aembedding(model=model, input=texts)
        except Exception as exc:
            raise _classify(
                exc, LLMRequest(purpose=purpose, messages=[], prompt_version="n/a")
            ) from exc
        return [item["embedding"] for item in response.data]

    async def is_reachable(self) -> bool:
        return await check_llm_gateway(self._settings)

    # -- internals ---------------------------------------------------------

    def _prepare(self, request: LLMRequest) -> list[dict[str, Any]]:
        """Redact, then flatten to the provider's message shape."""
        messages = (
            self._redactor.messages(request.messages)
            if self._redactor is not None
            else [{"role": m.role, "content": m.content} for m in request.messages]
        )
        return [{"role": m["role"], "content": m["content"]} for m in messages]

    async def _invoke(self, model: str, messages: list[dict[str, Any]], request: LLMRequest) -> Any:
        import litellm

        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "timeout": self._settings.llm.request_timeout_seconds,
            "num_retries": self._settings.llm.max_retries,
            "temperature": (
                request.temperature
                if request.temperature is not None
                else self._settings.llm.temperature
            ),
        }
        if self._settings.llm.api_key:
            kwargs["api_key"] = self._settings.llm.api_key
        if request.max_tokens is not None:
            kwargs["max_tokens"] = request.max_tokens
        if request.response_schema is not None:
            kwargs["response_format"] = {"type": "json_object"}

        if self._settings.llm.gateway_mode == "proxy":
            kwargs["base_url"] = self._settings.llm.proxy_url
        return await litellm.acompletion(**kwargs)

    async def _record(
        self,
        request: LLMRequest,
        *,
        model: str,
        usage: LLMUsage,
        latency: float,
        schema_valid: bool,
        error: str | None,
    ) -> None:
        if self._recorder is None:
            return
        await self._recorder.record(
            purpose=request.purpose,
            model=model,
            prompt_version=request.prompt_version,
            usage=usage,
            latency_ms=int(latency * 1000),
            schema_valid=schema_valid,
            error=error,
            metadata=request.metadata,
        )


async def check_llm_gateway(settings: Settings) -> bool:
    """Reachability probe. Cheap, and never raises."""
    try:
        import litellm

        model = settings.llm.model_for("classification")
        if not settings.llm.api_key:
            return False
        await litellm.acompletion(
            model=model,
            messages=[{"role": "user", "content": "ping"}],
            max_tokens=1,
            api_key=settings.llm.api_key,
            timeout=5,
        )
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


def _usage_from(raw: Any, model: str) -> LLMUsage:
    usage = _get(raw, "usage")
    prompt_tokens = int(_get(usage, "prompt_tokens") or 0)
    completion_tokens = int(_get(usage, "completion_tokens") or 0)
    return LLMUsage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cost_usd=_cost_of(model, prompt_tokens, completion_tokens),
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
