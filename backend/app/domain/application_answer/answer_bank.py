"""The answer bank domain (spec §32, §33).

An answer enters the bank only through an explicit
user decision: `save` without approval is a
programming error, not a policy choice. Question
variants map to one canonical answer, retrieval by
semantic similarity returns approved answers only,
and an answer banked for one company is flagged for
adaptation when reused for another - it is never
blindly reused.

Persistence is a port (`AnswerBankRepository`): the
SQL implementation over the existing `answer_bank`
table is deliberately out of scope here. The domain
owns the policy - approval gating, variant matching,
approved-only retrieval, adaptation flags - and the
repository owns the storage.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable

from app.domain.application_answer.classification import QuestionCategory
from app.domain.application_answer.sensitive import is_restricted
from app.domain.candidate.sensitive_data import SensitiveDataScan
from app.domain.common.clock import Clock, IdGenerator
from app.domain.common.errors import PermanentError
from app.domain.common.ids import AnswerId, CandidateId
from app.domain.common.text_norm import DEFAULT_NORMALIZER
from app.domain.ports import EmbeddingProvider

#: How many candidates the repository is asked for, so
#: the approved-only filter still has `limit` left.
_SEARCH_OVERFETCH = 2

_sensitive_scanner = SensitiveDataScan()


def normalize_question(label: str) -> str:
    """The canonical form a question is matched under."""
    return DEFAULT_NORMALIZER.normalize(label)


@dataclass(frozen=True, slots=True)
class BankedAnswer:
    """One approved answer, with the questions it answers.

    `approved_at` is None until the user approves the
    answer; a pending answer is stored but never
    served. `company` marks an answer written for one
    employer: reusing it elsewhere is an adaptation,
    not a copy.
    """

    id: AnswerId
    candidate_id: CandidateId
    question: str
    answer: str
    category: QuestionCategory
    variants: tuple[str, ...] = ()
    approved_at: datetime | None = None
    evidence_ids: tuple[str, ...] = ()
    is_preferred: bool = False
    is_eeo: bool = False
    company: str | None = None
    times_used: int = 0

    def __post_init__(self) -> None:
        if not self.question.strip():
            raise PermanentError(
                "a banked answer must carry a question",
                details={"id": str(self.id)},
            )
        if not self.answer.strip():
            raise PermanentError(
                "a banked answer must carry an answer",
                details={"id": str(self.id)},
            )
        object.__setattr__(self, "variants", tuple(v for v in self.variants if v.strip()))

    @property
    def is_approved(self) -> bool:
        return self.approved_at is not None

    def matches(self, question: str) -> bool:
        """Whether `question` is this answer's question or a variant."""
        return normalize_question(question) in self.normalized_variants()

    def normalized_variants(self) -> frozenset[str]:
        """The canonical forms of the question and its variants."""
        return frozenset(normalize_question(label) for label in (self.question, *self.variants))


@dataclass(frozen=True, slots=True)
class BankedAnswerMatch:
    """A retrieved answer, plus whether it must be adapted.

    `needs_adaptation` is True when the answer was
    written for a different company than the one being
    applied to: the answer is a starting point, never
    a blind reuse (spec §33).
    """

    answer: BankedAnswer
    needs_adaptation: bool


@runtime_checkable
class AnswerBankRepository(Protocol):
    """Persistence for banked answers.

    The SQL implementation maps onto the existing
    `answer_bank` table (which carries the embedding
    and its HNSW index); it is out of scope for this
    plan. `search_similar` ranks by the embedding the
    caller computed, so the ranking mechanism lives
    with the storage, not with the domain.
    """

    async def add(self, answer: BankedAnswer) -> BankedAnswer:
        """Store an answer."""
        ...

    async def list_for(self, candidate_id: CandidateId) -> list[BankedAnswer]:
        """Every answer of a candidate, approved or not."""
        ...

    async def search_similar(
        self,
        candidate_id: CandidateId,
        embedding: list[float],
        *,
        limit: int,
    ) -> list[BankedAnswer]:
        """The answers most similar to `embedding`, ranked."""
        ...


class AnswerBank:
    """The answer bank: approval-gated, variant-matched,
    semantically retrieved.

    Policy lives here, not in the repository: a
    repository may hold pending answers, but only the
    bank decides that an answer is servable.
    """

    def __init__(
        self,
        *,
        repository: AnswerBankRepository,
        embeddings: EmbeddingProvider,
        candidate_id: CandidateId,
        clock: Clock,
        ids: IdGenerator,
        scanner: SensitiveDataScan | None = None,
    ) -> None:
        self._repository = repository
        self._embeddings = embeddings
        self._candidate_id = candidate_id
        self._clock = clock
        self._ids = ids
        self._scanner = scanner or _sensitive_scanner

    async def save(
        self,
        *,
        question: str,
        answer: str,
        category: QuestionCategory,
        variants: tuple[str, ...] = (),
        evidence_ids: tuple[str, ...] = (),
        approved: bool,
        company: str | None = None,
        is_preferred: bool = False,
    ) -> BankedAnswer:
        """Store an answer the user explicitly approved.

        Saving is the approval: without the explicit
        flag there is no answer, because an answer the
        candidate never confirmed must never be reused.
        EEO and LEGAL answers are never banked - those
        questions are user decisions, not reusable
        text - and an answer carrying demographic
        content is rejected at the boundary.
        """
        if not approved:
            raise PermanentError(
                "saving an answer requires explicit user approval",
                details={"question": question},
            )
        if is_restricted(category):
            raise PermanentError(
                "EEO and LEGAL answers are never banked",
                details={"category": category.value},
            )
        if not self._scanner.is_clean(answer):
            raise PermanentError(
                "an answer carrying demographic content cannot be banked",
                details={"question": question},
            )
        banked = BankedAnswer(
            id=AnswerId(self._ids.new_id()),
            candidate_id=self._candidate_id,
            question=question,
            answer=answer,
            category=category,
            variants=variants,
            approved_at=self._clock.now(),
            evidence_ids=evidence_ids,
            is_preferred=is_preferred,
            company=company,
        )
        return await self._repository.add(banked)

    async def find_by_question(self, question: str) -> BankedAnswer | None:
        """The approved answer for a question, via variant matching."""
        normalized = normalize_question(question)
        for banked in await self._repository.list_for(self._candidate_id):
            if not banked.is_approved:
                continue
            if normalized in banked.normalized_variants():
                return banked
        return None

    async def search(
        self,
        query: str,
        *,
        company: str | None = None,
        limit: int = 5,
    ) -> list[BankedAnswerMatch]:
        """Retrieve approved answers similar to `query`.

        Only approved answers are served. An answer
        banked for a different company is returned with
        `needs_adaptation` set: it is a draft to adapt,
        never text to copy (spec §33).
        """
        embedding = await self._embeddings.embed_query(query)
        candidates = await self._repository.search_similar(
            self._candidate_id,
            embedding,
            limit=limit * _SEARCH_OVERFETCH,
        )
        matches: list[BankedAnswerMatch] = []
        for banked in candidates:
            if not banked.is_approved:
                continue
            needs_adaptation = (
                banked.company is not None
                and company is not None
                and normalize_question(banked.company) != normalize_question(company)
            )
            matches.append(BankedAnswerMatch(answer=banked, needs_adaptation=needs_adaptation))
            if len(matches) >= limit:
                break
        return matches


__all__ = [
    "AnswerBank",
    "AnswerBankRepository",
    "BankedAnswer",
    "BankedAnswerMatch",
    "normalize_question",
]
