"""Contract tests every `LLMProvider` must pass (eng. spec §49).

The base class asserts the Protocol shape and the documented
behaviour, not gateway internals: a provider that cannot satisfy
this contract cannot be the single door to every model. The
concrete suite proves the contract against the scripted
`FakeLLMProvider` — the substitute the suite uses whenever a
test is not marked `llm`.

The gateway itself (`LiteLLMGateway`) is deliberately absent
here: it needs a real provider and a network, so it is covered
by the `llm`-marked suite, not by the default gate.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.domain.common.errors import PermanentError
from app.domain.ports import (
    LLMMessage,
    LLMProvider,
    LLMRequest,
    LLMResponse,
)
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider

#: A strict output schema: one required string key.
SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["verdict"],
    "properties": {"verdict": {"type": "string"}},
}


def _request(purpose: str = "extraction") -> LLMRequest:
    return LLMRequest(
        purpose=purpose,
        messages=[LLMMessage(role="user", content="extract the facts")],
        prompt_version="v1",
    )


class LLMProviderContractTests:
    """The shared contract. A subclass sets `provider`."""

    provider: LLMProvider

    async def test_complete_returns_an_llm_response(self) -> None:
        response = await self.provider.complete(_request())
        assert isinstance(response, LLMResponse)
        assert isinstance(response.text, str)
        assert response.model
        assert response.finish_reason
        assert response.prompt_version == "v1"
        assert response.usage.prompt_tokens >= 0
        assert response.usage.completion_tokens >= 0

    async def test_complete_structured_returns_a_parsed_response(self) -> None:
        response = await self.provider.complete_structured(_request(), SCHEMA)
        assert isinstance(response, LLMResponse)
        assert response.parsed is not None
        assert response.parsed["verdict"]

    async def test_complete_structured_raises_on_a_schema_violation(self) -> None:
        """A schema violation is a `PermanentError`, never a fallback."""
        self.provider.fail_schema_violation(purpose="extraction")
        with pytest.raises(PermanentError):
            await self.provider.complete_structured(_request(), SCHEMA)

    async def test_embed_returns_one_vector_per_text(self) -> None:
        vectors = await self.provider.embed(["alpha", "beta", "gamma"])
        assert len(vectors) == 3
        for vector in vectors:
            assert isinstance(vector, list)
            assert all(isinstance(component, float) for component in vector)

    async def test_is_reachable_returns_a_bool(self) -> None:
        assert isinstance(await self.provider.is_reachable(), bool)

    async def test_the_port_is_runtime_checkable(self) -> None:
        assert isinstance(self.provider, LLMProvider)


class TestFakeLLMProviderSatisfiesTheContract(LLMProviderContractTests):
    """The scripted provider, with a fresh instance per test."""

    @pytest.fixture(autouse=True)
    def _provider(self) -> None:
        self.provider = FakeLLMProvider(default_response={"verdict": "match"})

    async def test_a_scripted_schema_violation_is_permanent(self) -> None:
        """The fake's failure modes are the gateway's failure modes."""
        self.provider.fail_schema_violation(purpose="extraction")
        with pytest.raises(PermanentError):
            await self.provider.complete(_request())

    async def test_a_scripted_timeout_is_transient(self) -> None:
        from app.domain.common.errors import TransientError

        self.provider.fail_timeout(purpose="extraction")
        with pytest.raises(TransientError):
            await self.provider.complete(_request())

    async def test_calls_are_recorded_with_their_purpose(self) -> None:
        await self.provider.complete(_request(purpose="job_matching"))
        assert [call.purpose for call in self.provider.calls] == ["job_matching"]
