"""Local model vectors preserve similarity and avoid repeat inference."""

import pytest

from app.domain.common.errors import PermanentError
from app.infrastructure.embeddings.local import LocalEmbeddingProvider
from app.infrastructure.retrieval.hybrid import cosine

pytestmark = pytest.mark.unit


class Encoder:
    def __init__(self):
        self.calls = 0

    def embed(self, texts):
        self.calls += 1
        return iter([[0.6, 0.8] for _ in texts])

    def query_embed(self, texts):
        self.calls += 1
        return iter([[1.0, 0.0] for _ in texts])


async def test_cached_document_and_query_modes_do_not_mix(settings):
    provider = LocalEmbeddingProvider(settings)
    model = Encoder()
    provider._model = model
    first = await provider.embed_documents(["Python backend", "Python backend"])
    again = await provider.embed_documents(["Python backend"])
    query = await provider.embed_query("Python backend")
    assert model.calls == 2
    assert first[0] == again[0] and len(query) == 1536
    assert cosine(first[0], query) == pytest.approx(0.6)
    first[0][0] = 99
    assert (await provider.embed_documents(["Python backend"]))[0][0] == 0.6


async def test_invalid_vectors_and_oversized_batches_are_refused(settings):
    provider = LocalEmbeddingProvider(settings)

    class Invalid:
        def embed(self, texts):
            return iter([[float("nan")]])

    provider._model = Invalid()
    with pytest.raises(PermanentError, match="invalid vector"):
        await provider.embed_documents(["Python"])
    with pytest.raises(PermanentError, match="batch or text limit"):
        await provider.embed_documents(["Python"] * 513)
