"""LiteLLM embeddings: the production provider.

The production `EmbeddingProvider`. Three properties are
pinned down:

* **The model comes from settings**, with a safe default,
  and the dimensions are declared.
* **A content-hash cache makes a second run of unchanged
  text free**: zero embedding calls.
* **Failures are classified**: a transport failure is
  `TransientError` (retryable), a malformed response is
  `PermanentError` (never retry).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import litellm
import pytest
from tests.fixtures.embedding_gateway import FixtureEmbeddingGateway

from app.domain.common.errors import PermanentError, TransientError
from app.infrastructure.embeddings.litellm_embeddings import (
    LiteLLMEmbeddingProvider,
)

pytestmark = pytest.mark.unit


@dataclass
class _LLMSettings:
    models: dict[str, str] = field(default_factory=dict)
    request_timeout_seconds: int = 60
    api_key: str = ""


@dataclass
class _AppSettings:
    llm: _LLMSettings = field(default_factory=_LLMSettings)


class _FakeItem:
    def __init__(self, embedding: list[float]) -> None:
        self.embedding = embedding


class _FakeResponse:
    def __init__(self, data: list[_FakeItem] | None) -> None:
        self.data = data


class APIConnectionError(Exception):
    """Named so the classifier maps it to TransientError."""


class UnprocessableEntityError(Exception):
    """Named so the classifier maps it to PermanentError."""


def _install(
    monkeypatch: pytest.MonkeyPatch,
    *,
    vectors: list[list[float]] | None = None,
    error: Exception | None = None,
    raw: _FakeResponse | None = None,
) -> list[dict[str, Any]]:
    """Replace `litellm.aembedding`, recording every call."""
    calls: list[dict[str, Any]] = []

    async def fake_aembedding(**kwargs: Any) -> _FakeResponse:
        calls.append(kwargs)
        if error is not None:
            raise error
        if raw is not None:
            return raw
        inputs: list[str] = kwargs["input"]
        if vectors is None:
            data = [_FakeItem([0.0]) for _ in inputs]
        else:
            data = [
                _FakeItem(vectors[index % len(vectors)]) for index in range(len(inputs))
            ]
        return _FakeResponse(data)

    monkeypatch.setattr(litellm, "aembedding", fake_aembedding)
    return calls


def _provider(
    models: dict[str, str] | None = None, **kwargs: Any
) -> LiteLLMEmbeddingProvider:
    if models is None:
        models = {"embeddings": "test/embeddings"}
    llm = _LLMSettings(models=models)
    settings = _AppSettings(llm=llm)
    return LiteLLMEmbeddingProvider(
        settings, gateway=FixtureEmbeddingGateway(settings), **kwargs
    )


class TestModelResolution:
    def test_model_comes_from_settings(self) -> None:
        assert _provider().model == "test/embeddings"

    def test_model_defaults_to_text_embedding_3_small(self) -> None:
        assert _provider(models={}).model == "text-embedding-3-small"

    def test_dimensions_default(self) -> None:
        assert _provider().dimensions == 1536

    def test_dimensions_are_configurable(self) -> None:
        assert _provider(dimensions=512).dimensions == 512


class TestEmbedding:
    async def test_embed_documents_returns_one_vector_per_text(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = _install(monkeypatch, vectors=[[1.0, 0.0], [0.0, 1.0]])
        vectors = await _provider().embed_documents(["a", "b"])
        assert vectors == [[1.0, 0.0], [0.0, 1.0]]
        assert calls[0]["input"] == ["a", "b"]
        assert calls[0]["model"] == "test/embeddings"

    async def test_embed_query_returns_a_vector(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install(monkeypatch, vectors=[[0.5, 0.5]])
        vector = await _provider().embed_query("a")
        assert vector == [0.5, 0.5]

    async def test_batches_all_texts_in_one_call(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = _install(monkeypatch, vectors=[[0.0]])
        await _provider().embed_documents(["a", "b", "c"])
        assert len(calls) == 1


class TestCache:
    async def test_second_run_of_unchanged_text_makes_zero_calls(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = _install(monkeypatch, vectors=[[1.0, 2.0, 3.0]])
        provider = _provider()
        first = await provider.embed_documents(["unchanged"])
        second = await provider.embed_documents(["unchanged"])
        assert first == second == [[1.0, 2.0, 3.0]]
        assert len(calls) == 1

    async def test_cache_is_shared_between_documents_and_query(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = _install(monkeypatch, vectors=[[1.0, 1.0]])
        provider = _provider()
        await provider.embed_documents(["shared"])
        await provider.embed_query("shared")
        assert len(calls) == 1

    async def test_changed_text_is_embedded_again(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = _install(monkeypatch, vectors=[[1.0], [2.0]])
        provider = _provider()
        await provider.embed_documents(["first"])
        await provider.embed_documents(["second"])
        assert len(calls) == 2


class TestErrorTaxonomy:
    async def test_transport_failure_is_transient(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install(monkeypatch, error=APIConnectionError("connection reset"))
        with pytest.raises(TransientError):
            await _provider().embed_query("a")

    async def test_timeout_is_transient(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _install(monkeypatch, error=TimeoutError("timed out"))
        with pytest.raises(TransientError):
            await _provider().embed_query("a")

    async def test_malformed_response_is_permanent(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install(monkeypatch, raw=_FakeResponse(None))
        with pytest.raises(PermanentError):
            await _provider().embed_query("a")

    async def test_wrong_vector_count_is_permanent(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install(monkeypatch, raw=_FakeResponse([_FakeItem([1.0])]))
        with pytest.raises(PermanentError):
            await _provider().embed_documents(["a", "b"])

    async def test_provider_rejection_is_permanent(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install(monkeypatch, error=UnprocessableEntityError("bad request"))
        with pytest.raises(PermanentError):
            await _provider().embed_query("a")
