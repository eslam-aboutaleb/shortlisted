"""LiteLLM-backed embeddings (sub-plan 2.3.3).

The production `EmbeddingProvider`. The model is
resolved from the `embeddings` role in settings, so
the embedding model is configured exactly like every
other model. Texts are embedded in one batched call,
and a sha256 content-hash cache makes a second run of
unchanged text free: a rebuild asks for the same fact
texts every time, and re-embedding them would be pure
waste. The cache is bounded (`CACHE_MAX_ENTRIES`,
LRU) so a long-lived process cannot grow it without
limit.
"""

from __future__ import annotations

import hashlib
from collections import OrderedDict
from typing import Any

from app.config.settings import Settings
from app.domain.common.errors import (
    PermanentError,
    TransientError,
    UnknownError,
)

#: The model used when settings do not name one.
DEFAULT_EMBEDDING_MODEL = "text-embedding-3-small"

#: Upper bound on the in-process content-hash cache. A long-lived
#: process embedding many unique texts must not grow the cache
#: without limit; the least-recently-used entry is evicted once
#: the bound is reached.
CACHE_MAX_ENTRIES = 4096


class LiteLLMEmbeddingProvider:
    """`EmbeddingProvider` backed by LiteLLM."""

    def __init__(self, settings: Settings, *, dimensions: int = 1536) -> None:
        self._settings = settings
        self._dimensions = dimensions
        self._cache: OrderedDict[str, list[float]] = OrderedDict()

    @property
    def model(self) -> str:
        return self._settings.llm.models.get("embeddings", DEFAULT_EMBEDDING_MODEL)

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        pending: list[str] = []
        seen: set[str] = set()
        for text in texts:
            key = _content_hash(text)
            if key not in self._cache and key not in seen:
                pending.append(text)
                seen.add(key)
        if pending:
            vectors = await self._embed(pending)
            for text, vector in zip(pending, vectors, strict=True):
                self._remember(_content_hash(text), vector)
        return [list(self._cache[_content_hash(text)]) for text in texts]

    async def embed_query(self, text: str) -> list[float]:
        key = _content_hash(text)
        cached = self._lookup(key)
        if cached is not None:
            return list(cached)
        vector = (await self._embed([text]))[0]
        self._remember(key, vector)
        return list(vector)

    def _lookup(self, key: str) -> list[float] | None:
        """The cached vector for `key`, refreshed as most-recently-used."""
        vector = self._cache.get(key)
        if vector is not None:
            self._cache.move_to_end(key)
        return vector

    def _remember(self, key: str, vector: list[float]) -> None:
        """Store `vector` for `key`, evicting the LRU entry past the bound."""
        self._cache[key] = vector
        self._cache.move_to_end(key)
        while len(self._cache) > CACHE_MAX_ENTRIES:
            self._cache.popitem(last=False)

    async def _embed(self, texts: list[str]) -> list[list[float]]:
        import litellm

        model = self.model
        try:
            response = await litellm.aembedding(
                model=model,
                input=texts,
                timeout=self._settings.llm.request_timeout_seconds,
            )
        except (TransientError, PermanentError):
            raise
        except Exception as exc:
            raise _classify(exc) from exc
        return _vectors_of(response, len(texts), model)


def _content_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _vectors_of(response: Any, count: int, model: str) -> list[list[float]]:
    """Extract one vector per input, or raise `PermanentError`.

    A response that does not carry exactly one vector per
    input is malformed: retrying it cannot succeed, so it
    is permanent, not transient.
    """
    data = getattr(response, "data", None)
    if not isinstance(data, (list, tuple)) or len(data) != count:
        raise PermanentError(
            f"{model}: embedding response was malformed",
            details={
                "expected": count,
                "received": len(data) if data is not None else 0,
            },
        )
    vectors: list[list[float]] = []
    for item in data:
        embedding = _embedding_of(item)
        if embedding is None:
            raise PermanentError(
                f"{model}: embedding response item had no vector",
                details={"model": model},
            )
        vectors.append([float(value) for value in embedding])
    return vectors


def _embedding_of(item: Any) -> Any:
    if isinstance(item, dict):
        return item.get("embedding")
    return getattr(item, "embedding", None)


def _classify(exc: Exception) -> Exception:
    """Map a provider exception onto the error taxonomy."""
    name = type(exc).__name__
    if any(
        token in name for token in ("Timeout", "RateLimit", "APIConnection", "ServiceUnavailable")
    ):
        return TransientError(f"embeddings: provider unavailable ({name})")
    if any(token in name for token in ("BadRequest", "UnprocessableEntity", "ContentPolicy")):
        return PermanentError(f"embeddings: provider rejected the request ({name})")
    return UnknownError(f"embeddings: provider call failed ({name})")


__all__ = ["DEFAULT_EMBEDDING_MODEL", "LiteLLMEmbeddingProvider"]
