"""LiteLLM-backed embeddings.

The production `EmbeddingProvider`. The model is
resolved from the `embeddings` role in settings, so
the embedding model is configured exactly like every
other model. Texts are embedded in batched calls,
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
from typing import Any, Final

from app.config.settings import Settings
from app.domain.common.errors import (
    BlockedError,
    PermanentError,
    TransientError,
    UnknownError,
)
from app.infrastructure.llm.gateway import LiteLLMGateway

#: The model used when settings do not name one.
DEFAULT_EMBEDDING_MODEL = "text-embedding-3-small"

#: Upper bound on the in-process content-hash cache. A long-lived
#: process embedding many unique texts must not grow the cache
#: without limit; the least-recently-used entry is evicted once
#: the bound is reached.
CACHE_MAX_ENTRIES = 4096

#: How many texts one embedding request carries.
#:
#: Deliberately far below `CACHE_MAX_ENTRIES`: a request larger than the cache
#: bound evicts entries the same call still has to hand back, so the window in
#: which an entry can disappear between being stored and being read is kept
#: small, and a single request to the provider stays a sane size.
EMBED_MAX_INPUTS: Final[int] = 512


class LiteLLMEmbeddingProvider:
    """`EmbeddingProvider` backed by LiteLLM."""

    def __init__(self, settings: Settings, *, dimensions: int = 1536, gateway: Any = None) -> None:
        self._settings = settings
        self._dimensions = dimensions
        self._cache: OrderedDict[str, list[float]] = OrderedDict()
        self._gateway = gateway or LiteLLMGateway(settings)

    @property
    def model(self) -> str:
        return self._settings.llm.models.get("embeddings", DEFAULT_EMBEDDING_MODEL)

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """One vector per text, in the order asked for.

        The vectors are read from a local pairing, never by re-subscripting
        `self._cache` at the end. The cache is bounded and LRU, so a batch
        larger than `CACHE_MAX_ENTRIES` evicts entries *this very call* has to
        return - including one that was cached before it started - and the
        subscript then raises `KeyError` on the earliest text of the batch.
        Holding the answer locally costs a reference and cannot go stale: the
        cache is only ever read through here.
        """
        keys = [_content_hash(text) for text in texts]
        resolved: dict[str, list[float]] = {}
        pending: list[str] = []
        seen: set[str] = set()
        for text, key in zip(texts, keys, strict=True):
            if key in resolved:
                continue
            cached = self._lookup(key)
            if cached is not None:
                resolved[key] = list(cached)
            elif key not in seen:
                # One entry per distinct text: a batch that repeats a text is
                # embedded once, not once per occurrence.
                seen.add(key)
                pending.append(text)

        for start in range(0, len(pending), EMBED_MAX_INPUTS):
            chunk = pending[start : start + EMBED_MAX_INPUTS]
            vectors = await self._embed(chunk)
            for text, vector in zip(chunk, vectors, strict=True):
                key = _content_hash(text)
                resolved[key] = vector
                self._remember(key, vector)

        return [list(resolved[key]) for key in keys]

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
        model = self.model
        try:
            # Same credential rule as the gateway's completion path: the
            # operator configures `APP_LLM__API_KEY`, never `OPENAI_API_KEY`,
            # so an embedding call that omits it only works when the process
            # environment happens to carry a key the app was never given.
            # `or None` keeps LiteLLM's own env fallback for a deployment that
            # deliberately configures the provider that way.
            vectors = await self._gateway.embed(texts, purpose="embeddings")
        except (TransientError, PermanentError, BlockedError):
            raise
        except Exception as exc:
            raise _classify(exc) from exc
        from types import SimpleNamespace

        return _vectors_of(
            SimpleNamespace(data=[{"embedding": vector} for vector in vectors]), len(texts), model
        )

    async def aclose(self) -> None:
        await self._gateway.aclose()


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
