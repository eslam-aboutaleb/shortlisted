"""Unit tests: the embedding cache is bounded, and a big batch still works.

The defect this suite exists to prevent is a `KeyError` on a large batch. The
cache is bounded at `CACHE_MAX_ENTRIES` and LRU, so embedding more than 4096
unique texts evicts entries *while the call that asked for them is still
running* - including one that was remembered a moment earlier. Reading the
answer back out of `self._cache` after the remember loop then raised on the
earliest text of the batch, and a rebuild of a large corpus crashed rather
than degrading.

Three properties are pinned:

* a batch of any size returns the right vector for every text, in order;
* cache **hits** survive: a rebuild re-embeds nothing unchanged;
* the bound and the LRU eviction survive: the fix is about the *read*, not a
  bigger cache. `CACHE_MAX_ENTRIES` is unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import litellm
import pytest
from tests.fixtures.embedding_gateway import FixtureEmbeddingGateway

from app.infrastructure.embeddings.litellm_embeddings import (
    CACHE_MAX_ENTRIES,
    EMBED_MAX_INPUTS,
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
    def __init__(self, data: list[_FakeItem]) -> None:
        self.data = data


def _vector_of(text: str) -> list[float]:
    """A vector derived from the text, so a mixed-up result fails loudly."""
    return [float(int(text.rsplit("-", 1)[1])), 1.0, 2.0]


def _texts(count: int, start: int = 0) -> list[str]:
    return [f"text-{index:06d}" for index in range(start, start + count)]


#: Labels outside the range `_texts` generates, for texts that are not part of a
#: numbered corpus: unchanged ones must keep their own vector.
_LEAD = "text-900001"
_CHANGED = "text-900002"
_LATER = "text-900003"


def _install(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Replace `litellm.aembedding`, recording the `input` of every call."""
    calls: list[list[str]] = []

    async def fake_aembedding(**kwargs: Any) -> _FakeResponse:
        inputs: list[str] = kwargs["input"]
        calls.append(list(inputs))
        return _FakeResponse([_FakeItem(_vector_of(text)) for text in inputs])

    monkeypatch.setattr(litellm, "aembedding", fake_aembedding)
    return calls


def _provider() -> LiteLLMEmbeddingProvider:
    # A settings stand-in rather than the real one: a test must not need the
    # `.env` the real loader reads, and only `llm.models` is ever consulted.
    settings = _AppSettings(llm=_LLMSettings(models={"embeddings": "test/embeddings"}))
    return LiteLLMEmbeddingProvider(settings, gateway=FixtureEmbeddingGateway(settings))  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# A batch larger than the cache bound
# ---------------------------------------------------------------------------


async def test_a_batch_bigger_than_the_cache_bound_returns_every_vector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The defect: this raised `KeyError` on the first text of the batch."""
    calls = _install(monkeypatch)
    texts = _texts(CACHE_MAX_ENTRIES + 128)
    vectors = await _provider().embed_documents(texts)

    assert len(vectors) == len(texts)
    assert vectors == [_vector_of(text) for text in texts]
    assert len(calls) > 1, "a batch this size must be chunked"


async def test_every_chunk_stays_below_the_cache_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A request larger than the bound evicts what it is still answering for."""
    calls = _install(monkeypatch)
    assert EMBED_MAX_INPUTS < CACHE_MAX_ENTRIES
    texts = _texts(CACHE_MAX_ENTRIES + 128)
    await _provider().embed_documents(texts)

    embedded = [text for call in calls for text in call]
    assert embedded == texts, "every distinct text embedded once, in order"
    assert [len(call) for call in calls] == [EMBED_MAX_INPUTS] * (
        len(texts) // EMBED_MAX_INPUTS
    ) + [len(texts) % EMBED_MAX_INPUTS]


async def test_a_text_cached_before_the_batch_is_still_returned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Worse than the young entry: an *old* one can be evicted mid-batch."""
    calls = _install(monkeypatch)
    provider = _provider()
    lead = await provider.embed_documents([_LEAD])
    assert len(calls) == 1

    texts = [_LEAD, *_texts(CACHE_MAX_ENTRIES + 64, start=1)]
    vectors = await provider.embed_documents(texts)

    assert vectors[0] == lead[0] == _vector_of(_LEAD)
    assert all(_LEAD not in call for call in calls[1:]), (
        "the cached text was not re-embedded"
    )


async def test_a_text_repeated_in_one_batch_is_embedded_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _install(monkeypatch)
    vectors = await _provider().embed_documents(["text-1", "text-2", "text-1"])
    assert vectors == [_vector_of("text-1"), _vector_of("text-2"), _vector_of("text-1")]
    assert sum(len(call) for call in calls) == 2


async def test_an_empty_batch_embeds_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _install(monkeypatch)
    assert await _provider().embed_documents([]) == []
    assert calls == []


# ---------------------------------------------------------------------------
# Cache hits survive
# ---------------------------------------------------------------------------


async def test_a_rebuild_of_unchanged_text_re_embeds_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The whole point of the cache: a second run is free."""
    calls = _install(monkeypatch)
    provider = _provider()
    texts = _texts(64)
    first = await provider.embed_documents(texts)
    second = await provider.embed_documents(texts)

    assert first == second
    assert len(calls) == 1
    assert sum(len(call) for call in calls) == 64


async def test_a_changed_text_is_embedded_again_and_the_rest_are_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _install(monkeypatch)
    provider = _provider()
    await provider.embed_documents(_texts(4))
    vectors = await provider.embed_documents([*_texts(3), _CHANGED])

    assert vectors[3] == _vector_of(_CHANGED)
    assert sum(len(call) for call in calls) == 5, "one new text, one embedding call"


async def test_the_returned_vectors_are_copies(monkeypatch: pytest.MonkeyPatch) -> None:
    """A caller mutating a returned vector must not corrupt the cache."""
    _install(monkeypatch)
    provider = _provider()
    first = await provider.embed_documents(["text-1"])
    first[0][0] = 999.0
    second = await provider.embed_documents(["text-1"])
    assert second[0] == _vector_of("text-1")


# ---------------------------------------------------------------------------
# The bound and the LRU survive
# ---------------------------------------------------------------------------


async def test_the_cache_stays_bounded_after_a_big_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The fix is about the read, so the bound is untouched."""
    _install(monkeypatch)
    provider = _provider()
    await provider.embed_documents(_texts(CACHE_MAX_ENTRIES + 512))
    assert len(provider._cache) == CACHE_MAX_ENTRIES


async def test_the_least_recently_used_entry_is_evicted_not_the_bound_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Eviction still happens: the earliest text of a big batch is gone."""
    _install(monkeypatch)
    provider = _provider()
    texts = _texts(CACHE_MAX_ENTRIES + 8)
    await provider.embed_documents(texts)

    assert provider._cache.get(_hash_of(texts[0])) is None
    assert provider._cache.get(_hash_of(texts[-1])) is not None


async def test_the_cache_bound_is_what_it_was() -> None:
    """A bigger bound would 'fix' the symptom and keep the leak."""
    assert CACHE_MAX_ENTRIES == 4096


async def test_a_query_after_a_big_batch_still_works(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`embed_query` is the other reader; it must not be left behind."""
    calls = _install(monkeypatch)
    provider = _provider()
    await provider.embed_documents(_texts(CACHE_MAX_ENTRIES + 16))
    before = len(calls)
    vector = await provider.embed_query(_LATER)
    assert vector == _vector_of(_LATER)
    await provider.embed_query(_LATER)
    assert len(calls) == before + 1


def _hash_of(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode()).hexdigest()
