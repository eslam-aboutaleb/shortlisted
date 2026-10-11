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

Two deterministic tiers sit in front of the embedding
one: alias matching (the question or one of its
variants, normalised) and the fuzzy tier
(`matching.py`, token-sort-ratio over the
normalizer). Both are free, and both are re-runnable by
a reviewer, which is what makes the cheapest tier of
the answer path also its most auditable. Neither ever
replaces semantic retrieval: a miss falls through to it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable

from app.domain.application_answer.classification import QuestionCategory
from app.domain.application_answer.matching import FuzzyMatchResult, FuzzyTier
from app.domain.application_answer.sensitive import is_restricted
from app.domain.candidate.sensitive_data import SensitiveDataScan
from app.domain.common.clock import Clock, IdGenerator
from app.domain.common.errors import PermanentError
from app.domain.common.ids import AnswerId, CandidateId
from app.domain.common.text_norm import DEFAULT_NORMALIZER
from app.domain.ports import EmbeddingProvider, FieldKind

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
    not a copy. `field_kind` is the control the answer
    was recorded against, so a question asked through
    the same kind of control prefers it - a long-form
    answer recorded for a textarea is evidence about a
    textarea question, and no evidence at all about a
    checkbox.
    """

    id: AnswerId
    candidate_id: CandidateId
    question: str
    answer: str
    category: QuestionCategory
    field_kind: FieldKind | None = None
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
    deterministically retrieved, semantically retrieved.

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
        fuzzy: FuzzyTier | None = None,
    ) -> None:
        self._repository = repository
        self._embeddings = embeddings
        self._candidate_id = candidate_id
        self._clock = clock
        self._ids = ids
        self._scanner = scanner or _sensitive_scanner
        self._fuzzy = fuzzy or FuzzyTier()

    async def save(
        self,
        *,
        question: str,
        answer: str,
        category: QuestionCategory,
        field_kind: FieldKind | None = None,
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
            field_kind=field_kind,
            variants=variants,
            approved_at=self._clock.now(),
            evidence_ids=evidence_ids,
            is_preferred=is_preferred,
            company=company,
        )
        return await self._repository.add(banked)

    async def find_by_question(self, question: str) -> BankedAnswer | None:
        """The approved, answerable answer for a question, via variant matching."""
        normalized = normalize_question(question)
        for banked in await self._repository.list_for(self._candidate_id):
            if not banked.is_approved or is_restricted(banked.category):
                continue
            if normalized in banked.normalized_variants():
                return banked
        return None

    async def find_deterministic(
        self,
        query: str,
        *,
        field_kind: FieldKind = FieldKind.UNKNOWN,
        company: str | None = None,
    ) -> BankedAnswerMatch | None:
        """The answer for `query` with no embedding and no model.

        Alias matching first - the question, or one of the variants it
        was recorded with, normalised - then the fuzzy tier. Both tiers
        exclude a pending or restricted answer, and both mark an answer
        banked for another employer as needing adaptation, so whichever
        tier answers, it answers the same way.
        """
        banked = await self.find_by_question(query)
        if banked is not None:
            return BankedAnswerMatch(
                answer=banked,
                needs_adaptation=_needs_adaptation(banked, company),
            )
        return await self.fuzzy_find(query, field_kind=field_kind, company=company)

    async def fuzzy_find(
        self,
        query: str,
        *,
        field_kind: FieldKind = FieldKind.UNKNOWN,
        company: str | None = None,
    ) -> BankedAnswerMatch | None:
        """The banked answer `query` is near-exactly, by token-sort-ratio.

        Scored against the question and every variant it recorded, over
        approved answerable answers only. A match below the tier's exact
        band comes back flagged for adaptation, and anything below its
        near band is not a match at all - the caller falls through to
        semantic retrieval rather than being handed an answer that
        merely looks like the right one.
        """
        best: tuple[BankedAnswer, FuzzyMatchResult] | None = None
        for banked in await self._repository.list_for(self._candidate_id):
            if not banked.is_approved or is_restricted(banked.category):
                continue
            result = self._fuzzy.evaluate(
                self._fuzzy.scorer.best_score(query, (banked.question, *banked.variants)),
                bonus=self._kind_bonus(banked, field_kind),
                adapted=_needs_adaptation(banked, company),
            )
            if result is None:
                continue
            if best is None or result.score > best[1].score:
                best = (banked, result)
        if best is None:
            return None
        return BankedAnswerMatch(answer=best[0], needs_adaptation=best[1].adapted)

    def _kind_bonus(self, banked: BankedAnswer, asked: FieldKind) -> float:
        """The preference for a record taken against the question's own kind.

        An unknown kind on either side earns nothing: preferring two
        records because both controls are unlabelled would be preferring
        nothing at all.
        """
        recorded = banked.field_kind
        if recorded is None or recorded is not asked or asked is FieldKind.UNKNOWN:
            return 0.0
        return self._fuzzy.kind_preference.for_kind(asked)

    async def search(
        self,
        query: str,
        *,
        company: str | None = None,
        limit: int = 5,
    ) -> list[BankedAnswerMatch]:
        """Retrieve approved answers similar to `query`.

        The deterministic tier runs first and costs nothing. A banked
        answer the query is near-exactly - same employer, nothing to
        adapt - is returned on its own and the embedding call is never
        made: the caller asked a question that has already been answered,
        so there is nothing to rank. Anything else, a near match or no
        match at all, falls through to embedding retrieval unchanged.
        """
        exact = await self.fuzzy_find(query, company=company)
        if exact is not None and not exact.needs_adaptation:
            return [exact]
        embedding = await self._embeddings.embed_query(query)
        candidates = await self._repository.search_similar(
            self._candidate_id,
            embedding,
            limit=limit * _SEARCH_OVERFETCH,
        )
        matches: list[BankedAnswerMatch] = []
        for banked in candidates:
            if not banked.is_approved or is_restricted(banked.category):
                continue
            matches.append(
                BankedAnswerMatch(
                    answer=banked,
                    needs_adaptation=_needs_adaptation(banked, company),
                )
            )
            if len(matches) >= limit:
                break
        return matches


def _needs_adaptation(banked: BankedAnswer, company: str | None) -> bool:
    """Whether `banked` was written for a different employer than `company`.

    The flag is the whole policy: an answer banked for one company is a
    draft to adapt for another, never text to copy (spec §33).
    """
    return (
        banked.company is not None
        and company is not None
        and normalize_question(banked.company) != normalize_question(company)
    )


__all__ = [
    "AnswerBank",
    "AnswerBankRepository",
    "AnswerId",
    "BankedAnswer",
    "BankedAnswerMatch",
    "normalize_question",
]
