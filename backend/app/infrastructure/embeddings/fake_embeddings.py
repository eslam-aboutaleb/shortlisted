"""Deterministic fake embeddings for tests.

The project's substitute for mocking the embedding
provider. Vectors are seeded from the text's own hash,
so the same text always yields the same vector regardless
of call order or provider instance - retrieval tests stay
reproducible without a real provider. Every embedded text
is recorded in `calls`, so a test can assert which texts
were embedded; most importantly, that a structured query
embedded nothing at all.
"""

from __future__ import annotations

import hashlib

from app.domain.common.clock import SeededRandomSource


class FakeEmbeddingProvider:
    """A deterministic, content-derived `EmbeddingProvider`.

    The vector for a text is drawn from a `SeededRandomSource`
    seeded by the text's sha256, so it is a pure function of the
    text. This is not a real embedding: tests that need semantic
    behaviour must assert ranking semantics, not vector values.
    """

    def __init__(self, *, dimensions: int = 8, seed: int = 0) -> None:
        self.dimensions = dimensions
        self.model = "fake/embeddings"
        #: Every text embedded, in order, by either method.
        self.calls: list[str] = []
        self._seed = seed

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.calls.extend(texts)
        return [self._vector(text) for text in texts]

    async def embed_query(self, text: str) -> list[float]:
        self.calls.append(text)
        return self._vector(text)

    def _vector(self, text: str) -> list[float]:
        digest = hashlib.sha256(text.encode()).digest()
        source = SeededRandomSource(int.from_bytes(digest[:8], "big") + self._seed)
        return [source.random() for _ in range(self.dimensions)]


__all__ = ["FakeEmbeddingProvider"]
