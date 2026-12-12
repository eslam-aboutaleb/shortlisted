"""Host-model judgments remain schema checked, bounded and data-only."""

import asyncio
import json

import pytest

from app.domain.common.errors import PermanentError
from app.domain.ports import LLMMessage, LLMRequest, LLMUsage
from app.infrastructure.llm.codex import CodexGateway

pytestmark = pytest.mark.unit
SCHEMA = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
    "additionalProperties": False,
}
REQUEST = LLMRequest(
    purpose="classification",
    messages=[LLMMessage(role="user", content="Check evidence.")],
    prompt_version="test-v1",
)


@pytest.fixture
def gateway(settings, monkeypatch):
    settings = settings.model_copy(deep=True)
    settings.llm.gateway_mode = "codex"
    provider = CodexGateway(settings)

    async def record(*args, **kwargs):
        pass

    monkeypatch.setattr(provider, "_record", record)
    return provider


async def test_return_is_schema_checked_and_cost_is_unknown(gateway, monkeypatch):
    async def execute(payload):
        assert json.loads(payload)["response_schema"] == SCHEMA
        return {"ok": True}, LLMUsage(prompt_tokens=123, completion_tokens=7, cost_usd=None)

    monkeypatch.setattr(gateway, "_execute", execute)
    response = await gateway.complete_structured(REQUEST, SCHEMA)
    assert response.parsed == {"ok": True}
    assert response.usage.cost_usd is None
    assert response.usage.total_tokens == 130


async def test_invalid_output_is_refused_without_regeneration(gateway, monkeypatch):
    calls = []

    async def execute(payload):
        calls.append(payload)
        return {"ok": "yes"}, LLMUsage(cost_usd=None)

    monkeypatch.setattr(gateway, "_execute", execute)
    with pytest.raises(PermanentError, match="schema validation"):
        await gateway.complete_structured(REQUEST, SCHEMA)
    assert len(calls) == 1


async def test_input_limit_prevents_host_call(gateway, monkeypatch):
    gateway._settings.llm.codex_max_input_chars = 10

    async def forbidden(payload):
        pytest.fail("Oversized data reached the host")

    monkeypatch.setattr(gateway, "_execute", forbidden)
    with pytest.raises(PermanentError, match="context bound"):
        await gateway.complete_structured(REQUEST, SCHEMA)


async def test_concurrent_model_calls_are_serialized(gateway, monkeypatch):
    active = 0
    peak = 0

    async def execute(payload):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return {"ok": True}, LLMUsage(cost_usd=None)

    monkeypatch.setattr(gateway, "_execute", execute)
    await asyncio.gather(*(gateway.complete_structured(REQUEST, SCHEMA) for _ in range(3)))
    assert peak == 1


async def test_plain_completion_returns_text_instead_of_json_wrapper(gateway, monkeypatch):
    async def execute(payload):
        return {"text": "Ready."}, LLMUsage(cost_usd=None)

    monkeypatch.setattr(gateway, "_execute", execute)
    response = await gateway.complete(REQUEST)
    assert response.text == "Ready." and response.parsed is None
