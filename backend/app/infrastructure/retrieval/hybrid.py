"""Hybrid retrieval over the evidence store.

Sub-plan 2.3.4. Three arms, fused with Reciprocal Rank
Fusion:

* **Structured** - exact attribute filters
  (``category``, ``organization``). Answered without an
  embedding, because an exact match is always more
  precise than a vector similarity and the database
  already knows the answer.
* **Keyword** - token overlap between the query and the
  fact's searchable text.
* **Vector** - cosine similarity between the query
  embedding and the fact embeddings.

Fusion is what makes hybrid retrieval beat either arm
alone: a fact that is only keyword-similar *or* only
vector-similar still ranks, but a fact that is both
ranks highest. That is the property the tests pin down.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from enum import Enum
from typing import Any

from app.domain.candidate.career import CareerFact
from app.domain.common.ids import CandidateId
from app.domain.common.text_norm import KEYWORD_NORMALIZER
from app.domain.ports import RetrievedChunk

#: Default RRF constant. 60 is the conventional value;
#: it dampens the advantage of rank 1 over rank 2 so a
#: fact that ranks second in two arms can beat a fact
#: that ranks first in one.
DEFAULT_RRF_K = 60


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine similarity, ``0.0`` for a zero vector.

    A zero vector has no direction, so it is similar to
    nothing - not even another zero vector.
    """
    if len(a) != len(b):
        raise ValueError("vectors must have equal length")
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def reciprocal_rank_fusion(
    ranked_lists: Sequence[Sequence[str]],
    *,
    k: int = DEFAULT_RRF_K,
) -> dict[str, float]:
    """Fuse several ranked lists into one score per id.

    Each id scores ``1 / (k + rank)`` in every list that
    contains it, so an id present in two lists outranks
    an id present in one, even if the latter is rank 1.
    """
    scores: dict[str, float] = {}
    for ranked in ranked_lists:
        for rank, item_id in enumerate(ranked):
            scores[item_id] = scores.get(item_id, 0.0) + 1.0 / (k + rank + 1)
    return scores


def _fact_text(fact: CareerFact) -> str:
    """The searchable text of a fact: what is embedded
    and what the keyword arm matches against."""
    parts = [fact.title]
    if fact.organization:
        parts.append(fact.organization)
    if fact.description:
        parts.append(fact.description)
    return " ".join(parts)


def _tokens(text: str) -> list[str]:
    return KEYWORD_NORMALIZER.tokens(text)


class HybridRetriever:
    """Hybrid retrieval over an in-memory fact index.

    This is the reference implementation of the
    :class:`~app.domain.ports.Retriever` port. It is
    deliberately in-memory: the port is what the
    application depends on, and a vector-database
    implementation would satisfy the same contract.
    """

    def __init__(
        self,
        facts: Sequence[CareerFact],
        embeddings: Any,
        *,
        k: int = DEFAULT_RRF_K,
        similarity_threshold: float = 0.0,
    ) -> None:
        self._facts = list(facts)
        self._embeddings = embeddings
        self._k = k
        self._similarity_threshold = similarity_threshold
        self._doc_vectors: list[list[float]] | None = None

    async def search(
        self,
        query: str,
        *,
        candidate_id: CandidateId,
        limit: int = 20,
        filters: dict[str, Any] | None = None,
    ) -> list[RetrievedChunk]:
        """Retrieve the facts most relevant to ``query``.

        A structured filter is answered by the structured
        arm alone - vector search is skipped, because an
        exact attribute match cannot be improved by a
        similarity score.
        """
        candidate_facts = [f for f in self._facts if f.candidate_id == candidate_id]
        if not candidate_facts:
            return []

        if filters:
            structured = self._structured(filters, candidate_facts)
            if structured:
                keyword = self._keyword_scores(query, structured)
                keyword_ranked = _ranked_ids(keyword)
                structured_ranked = [f.id for f in structured]
                fused = reciprocal_rank_fusion([structured_ranked, keyword_ranked], k=self._k)
                return self._chunks(structured, fused, limit)

        keyword = self._keyword_scores(query, candidate_facts)
        vector = await self._vector_scores(query, candidate_facts)
        keyword_ranked = _ranked_ids(keyword)
        vector_ranked = _ranked_ids(vector)
        fused = reciprocal_rank_fusion([keyword_ranked, vector_ranked], k=self._k)
        return self._chunks(candidate_facts, fused, limit)

    # -- arms ----------------------------------------------------------

    def _structured(
        self,
        filters: dict[str, Any],
        facts: Sequence[CareerFact],
    ) -> list[CareerFact]:
        """Facts matching every filter exactly."""
        return [
            fact
            for fact in facts
            if all(_attribute_matches(fact, key, value) for key, value in filters.items())
        ]

    def _keyword_scores(self, query: str, facts: Sequence[CareerFact]) -> dict[str, float]:
        """Token-overlap score per fact id."""
        query_tokens = set(_tokens(query))
        if not query_tokens:
            return {}
        scores: dict[str, float] = {}
        for fact in facts:
            fact_tokens = set(_tokens(_fact_text(fact)))
            overlap = len(query_tokens & fact_tokens)
            if overlap:
                scores[fact.id] = overlap / len(query_tokens)
        return scores

    async def _vector_scores(self, query: str, facts: Sequence[CareerFact]) -> dict[str, float]:
        """Cosine similarity per fact id, above threshold."""
        if not facts:
            return {}
        texts = [_fact_text(fact) for fact in facts]
        doc_vectors = await self._embed_documents(texts)
        query_vector = await self._embeddings.embed_query(query)
        scores: dict[str, float] = {}
        for fact, vector in zip(facts, doc_vectors, strict=True):
            similarity = cosine(query_vector, vector)
            if similarity > self._similarity_threshold:
                scores[fact.id] = similarity
        return scores

    async def _embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Embed fact texts once, then reuse the vectors."""
        if self._doc_vectors is None:
            self._doc_vectors = [
                list(vector) for vector in await self._embeddings.embed_documents(texts)
            ]
        return self._doc_vectors

    # -- output --------------------------------------------------------

    def _chunks(
        self,
        facts: Sequence[CareerFact],
        fused: dict[str, float],
        limit: int,
    ) -> list[RetrievedChunk]:
        by_id = {str(fact.id): fact for fact in facts}
        ranked = sorted(fused.items(), key=lambda item: (-item[1], item[0]))
        chunks: list[RetrievedChunk] = []
        for fact_id, score in ranked[:limit]:
            fact = by_id.get(fact_id)
            if fact is None:
                continue
            chunks.append(
                RetrievedChunk(
                    content=fact.title,
                    source_type="career_fact",
                    source_id=fact.id,
                    score=score,
                    metadata={
                        "category": fact.category.value,
                        "organization": fact.organization,
                    },
                )
            )
        return chunks


def _ranked_ids(scores: dict[str, float]) -> list[str]:
    """Ids ordered by score, descending."""
    return [fact_id for fact_id, _ in sorted(scores.items(), key=lambda item: (-item[1], item[0]))]


def _attribute_matches(fact: CareerFact, key: str, value: Any) -> bool:
    """Whether a fact attribute equals a filter value.

    Enum attributes compare by value, so a filter of
    ``{"category": "skill"}`` matches ``FactCategory.SKILL``.
    """
    attribute = getattr(fact, key, None)
    if attribute is None:
        return False
    if isinstance(attribute, Enum):
        return bool(attribute.value == value)
    return str(attribute) == str(value)


__all__ = [
    "DEFAULT_RRF_K",
    "HybridRetriever",
    "cosine",
    "reciprocal_rank_fusion",
]
