"""Injected fake gateway boundary for embedding cache/adapter unit contracts."""

from typing import Any

import litellm

from app.infrastructure.embeddings.litellm_embeddings import _vectors_of


class FixtureEmbeddingGateway:
    def __init__(self, settings: Any) -> None:
        self.settings = settings

    async def embed(
        self, texts: list[str], *, purpose: str = "embeddings"
    ) -> list[list[float]]:
        model = self.settings.llm.models.get(purpose, "text-embedding-3-small")
        raw = await litellm.aembedding(
            model=model,
            input=texts,
            timeout=self.settings.llm.request_timeout_seconds,
            api_key=getattr(self.settings.llm, "api_key", None) or None,
        )
        return _vectors_of(raw, len(texts), model)
