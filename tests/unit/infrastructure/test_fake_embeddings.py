"""Deterministic fake embeddings (sub-plan 2.3.3).

The fake is the test double every non-`llm` test uses. Two
properties are pinned down:

* **Determinism.** The same text always yields the same
  vector, regardless of call order or provider instance,
  so retrieval tests are reproducible.
* **An assertable call log.** Every embedded text is
  recorded, so a test can prove - for instance - that a
  structured query embedded nothing at all.
"""

from __future__ import annotations

import pytest

from app.domain.ports import EmbeddingProvider
from app.infrastructure.embeddings.fake_embeddings import (
    FakeEmbeddingProvider,
)

pytestmark = pytest.mark.unit


class TestDeterminism:
    async def test_same_text_yields_the_same_vector(self) -> None:
        provider = FakeEmbeddingProvider()
        first = await provider.embed_query("Python developer")
        second = await provider.embed_query("Python developer")
        assert first == second

    async def test_vectors_are_independent_of_call_order(self) -> None:
        provider = FakeEmbeddingProvider()
        alone = await provider.embed_query("FastAPI")
        await provider.embed_query("Python")
        after = await provider.embed_query("FastAPI")
        assert alone == after

    async def test_different_instances_agree(self) -> None:
        first = FakeEmbeddingProvider()
        second = FakeEmbeddingProvider()
        a = await first.embed_query("Python")
        b = await second.embed_query("Python")
        assert a == b

    async def test_different_texts_differ(self) -> None:
        provider = FakeEmbeddingProvider()
        a = await provider.embed_query("Python")
        b = await provider.embed_query("PostgreSQL")
        assert a != b

    async def test_documents_and_query_agree_for_the_same_text(self) -> None:
        provider = FakeEmbeddingProvider()
        (document,) = await provider.embed_documents(["Python"])
        query = await provider.embed_query("Python")
        assert document == query


class TestShape:
    async def test_dimensions_are_fixed(self) -> None:
        provider = FakeEmbeddingProvider(dimensions=4)
        vector = await provider.embed_query("Python")
        assert len(vector) == provider.dimensions == 4

    async def test_documents_return_one_vector_per_text(self) -> None:
        provider = FakeEmbeddingProvider()
        vectors = await provider.embed_documents(["a", "b", "c"])
        assert len(vectors) == 3
        assert all(len(vector) == provider.dimensions for vector in vectors)

    def test_model_is_declared(self) -> None:
        assert FakeEmbeddingProvider().model


class TestCallLog:
    async def test_embed_documents_records_every_text(self) -> None:
        provider = FakeEmbeddingProvider()
        await provider.embed_documents(["a", "b"])
        assert provider.calls == ["a", "b"]

    async def test_embed_query_records_the_text(self) -> None:
        provider = FakeEmbeddingProvider()
        await provider.embed_query("a")
        assert provider.calls == ["a"]


class TestProtocol:
    def test_satisfies_the_embedding_provider_port(self) -> None:
        provider = FakeEmbeddingProvider()
        assert isinstance(provider, EmbeddingProvider)
