"""Local semantic embeddings, with no model API calls or host tokens.

The model's native vector is zero-padded to the existing 1536-dimensional store.
Padding preserves cosine similarity; the model id identifies this representation
so existing vectors from other models are never silently interchangeable.
"""

from __future__ import annotations

import asyncio
import math
from collections import OrderedDict
from typing import Any

from app.config.settings import Settings
from app.domain.common.errors import PermanentError


class LocalEmbeddingProvider:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._model: Any = None
        self._lock = asyncio.Lock()
        self._cache: OrderedDict[tuple[str, str], list[float]] = OrderedDict()

    @property
    def model(self) -> str:
        return f"fastembed/{self._settings.llm.local_embedding_model}:pad1536"

    @property
    def dimensions(self) -> int:
        return 1536

    def _encode(self, texts: list[str], query: bool) -> list[list[float]]:
        if self._model is None:
            from fastembed import TextEmbedding

            self._model = TextEmbedding(
                model_name=self._settings.llm.local_embedding_model,
                cache_dir=self._settings.llm.local_embedding_cache,
                threads=2,
            )
        encoded = self._model.query_embed(texts) if query else self._model.embed(texts)
        result = []
        for vector in encoded:
            values = [float(number) for number in vector]
            if not values or len(values) > self.dimensions or not all(map(math.isfinite, values)):
                raise PermanentError("Local embedding model returned an invalid vector.")
            result.append(values + [0.0] * (self.dimensions - len(values)))
        if len(result) != len(texts):
            raise PermanentError("Local embedding count does not match its input.")
        return result

    async def _embed(self, texts: list[str], query: bool = False) -> list[list[float]]:
        if len(texts) > 512 or any(len(text) > 32000 for text in texts):
            raise PermanentError("Local embedding input exceeds its batch or text limit.")
        async with self._lock:
            prefix = "query" if query else "document"
            missing = list(
                dict.fromkeys(text for text in texts if (prefix, text) not in self._cache)
            )
            if missing:
                vectors = await asyncio.to_thread(self._encode, missing, query)
                for text, vector in zip(missing, vectors, strict=True):
                    self._cache[(prefix, text)] = vector
            result = [list(self._cache[(prefix, text)]) for text in texts]
            for text in texts:
                self._cache.move_to_end((prefix, text))
            while len(self._cache) > 4096:
                self._cache.popitem(last=False)
            return result

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return await self._embed(texts)

    async def embed_query(self, text: str) -> list[float]:
        return (await self._embed([text], query=True))[0]

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return await self.embed_documents(texts)
