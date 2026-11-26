"""The answer bank's deterministic tiers (plan 26).

Two tiers stand in front of the embedding one, and both must earn their
place the same way: a question the candidate has already answered is
answered again for nothing, and a question that merely looks like one
that was answered is not. The scores are pinned next to the assertions
because a tier whose numbers nobody looked at is a tier nobody can
audit, and because running *before* the embedding call is only safe if
a miss leaves the caller with exactly what it would have got anyway.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.domain.application_answer.answer_bank import (
    AnswerBank,
    BankedAnswer,
    BankedAnswerMatch,
)
from app.domain.application_answer.classification import QuestionCategory
from app.domain.application_answer.matching import FieldKindPreference, FuzzyTier
from app.domain.common.clock import FrozenClock, SequentialGenerator
from app.domain.common.ids import AnswerId, CandidateId
from app.domain.ports import FieldKind
from app.infrastructure.llm.fakes.fake_llm import FakeEmbeddingProvider

pytestmark = pytest.mark.unit

_CANDIDATE = CandidateId("test-candidate")
_NOW = datetime(2024, 6, 1, 12, 0, tzinfo=UTC)

#: The label an answer was banked under, and what is asked against it.
#: `_NEAR_EXACT` is the same question with its words reordered, `_NEAR` is
#: the same question with words dropped, `_SHARES_A_WORD` names Python and
#: asks something else entirely, and `_NOT_EVEN_CLOSE` shares nothing.
_BANKED = "Describe your experience with Python"
_NEAR_EXACT = "Describe your Python experience?"
_NEAR = "Years of Python?"
_NEAR_LABEL = "How many years of Python?"
_SHARES_A_WORD = "Which Python version do you use?"
_NOT_EVEN_CLOSE = "What is your notice period?"
#: A question the near band refuses, which a same-kind bonus lifts over it.
_BELOW_THE_BAND = "Python years of experience"

_BANKED_ANSWER = (
    "Six years of Python, mostly FastAPI services on Google Cloud Platform."
)


class MemoryAnswerBankRepository:
    """In-memory double, with the ranking call the tiers must not make counted.

    The deterministic tiers exist to avoid that call, so whether it ran is
    an assertion and not an implementation detail.
    """

    def __init__(self) -> None:
        self._answers: list[BankedAnswer] = []
        self.search_similar_calls = 0

    async def add(self, answer: BankedAnswer) -> BankedAnswer:
        self._answers.append(answer)
        return answer

    async def list_for(self, candidate_id: CandidateId) -> list[BankedAnswer]:
        return [a for a in self._answers if a.candidate_id == candidate_id]

    async def search_similar(
        self,
        candidate_id: CandidateId,
        embedding: list[float],
        *,
        limit: int,
    ) -> list[BankedAnswer]:
        self.search_similar_calls += 1
        return [a for a in self._answers if a.candidate_id == candidate_id][:limit]


class _Bank:
    """A bank and its collaborators, assembled for one test."""

    def __init__(self, fuzzy: FuzzyTier | None = None) -> None:
        self.repository = MemoryAnswerBankRepository()
        self.embeddings = FakeEmbeddingProvider()
        self.answers = AnswerBank(
            repository=self.repository,
            embeddings=self.embeddings,
            candidate_id=_CANDIDATE,
            clock=FrozenClock(_NOW),
            ids=SequentialGenerator("answer"),
            fuzzy=fuzzy,
        )

    async def save(
        self,
        question: str = _BANKED,
        *,
        answer: str = _BANKED_ANSWER,
        category: QuestionCategory = QuestionCategory.OPEN_ENDED,
        field_kind: FieldKind | None = None,
        variants: tuple[str, ...] = (),
        company: str | None = None,
    ) -> BankedAnswer:
        return await self.answers.save(
            question=question,
            answer=answer,
            category=category,
            field_kind=field_kind,
            variants=variants,
            company=company,
            approved=True,
        )

    async def raw(self, answer: BankedAnswer) -> BankedAnswer:
        """An answer the repository holds but the bank never approved."""
        return await self.repository.add(answer)

    def banked_answer(
        self,
        question: str,
        *,
        category: QuestionCategory = QuestionCategory.OPEN_ENDED,
        approved: bool = True,
    ) -> BankedAnswer:
        return BankedAnswer(
            id=AnswerId("raw-1"),
            candidate_id=_CANDIDATE,
            question=question,
            answer=_BANKED_ANSWER,
            category=category,
            approved_at=_NOW if approved else None,
        )


@pytest.fixture
def holder() -> _Bank:
    return _Bank()


class TestAliasTier:
    async def test_an_alias_is_answered_by_name(self, holder: _Bank) -> None:
        await holder.save(variants=("Tell us about your Python work",))
        for label in (
            _BANKED,
            _BANKED.upper(),
            "  describe your EXPERIENCE with python  ",
        ):
            match = await holder.answers.find_deterministic(label)
            assert match is not None, label
            assert match.answer.answer == _BANKED_ANSWER
            assert match.needs_adaptation is False

    async def test_a_recorded_variant_is_answered_by_name(self, holder: _Bank) -> None:
        await holder.save(variants=("Python: the short version",))
        match = await holder.answers.find_deterministic("python the short version")
        assert match is not None
        assert match.answer.answer == _BANKED_ANSWER

    async def test_a_restricted_answer_is_never_the_alias_answer(
        self, holder: _Bank
    ) -> None:
        """A category the bank refuses to store could still be injected by a
        repository, and a demographic answer is never served by name."""
        await holder.raw(
            holder.banked_answer("What is your race?", category=QuestionCategory.EEO)
        )
        assert await holder.answers.find_deterministic("What is your race?") is None

    async def test_a_pending_answer_is_never_answered(self, holder: _Bank) -> None:
        await holder.raw(holder.banked_answer(_BANKED, approved=False))
        assert await holder.answers.find_deterministic(_BANKED) is None


class TestFuzzyTier:
    async def test_a_near_exact_question_is_reused_as_it_stands(
        self, holder: _Bank
    ) -> None:
        await holder.save(field_kind=FieldKind.TEXTAREA)
        match = await holder.answers.fuzzy_find(
            _NEAR_EXACT, field_kind=FieldKind.TEXTAREA
        )
        assert match is not None
        assert match.answer.question == _BANKED
        assert match.needs_adaptation is False

    async def test_a_near_match_is_flagged_for_adaptation(self, holder: _Bank) -> None:
        await holder.save(question=_NEAR_LABEL, field_kind=FieldKind.TEXT)
        match = await holder.answers.fuzzy_find(_NEAR, field_kind=FieldKind.TEXT)
        assert match is not None
        assert match.answer.question == _NEAR_LABEL
        assert match.needs_adaptation is True

    async def test_a_question_that_only_shares_a_word_is_not_a_match(
        self, holder: _Bank
    ) -> None:
        await holder.save()
        assert await holder.answers.fuzzy_find(_SHARES_A_WORD) is None
        assert await holder.answers.fuzzy_find(_NOT_EVEN_CLOSE) is None

    async def test_java_is_not_javascript(self, holder: _Bank) -> None:
        """The whole-word boundary, checked where it would do damage.

        Two questions differing by one word can never reach the exact
        band - the shared words dominate the score, and the differing
        token keeps it in the eighties - so a Java answer is never
        reused as it stands for a JavaScript question. It is surfaced,
        flagged for adaptation, or not at all.
        """
        await holder.save(question="Do you know Java?")
        match = await holder.answers.fuzzy_find("Do you know JavaScript?")
        assert match is not None
        assert match.answer.question == "Do you know Java?"
        assert match.needs_adaptation is True
        assert FuzzyTier().scorer.score("java", "JavaScript") == pytest.approx(
            57.14, abs=0.01
        )

    async def test_the_best_matching_answer_wins(self, holder: _Bank) -> None:
        await holder.save(question=_BANKED, answer="Six years.")
        await holder.save(question=_NEAR_LABEL, answer="Six years of Python.")
        match = await holder.answers.fuzzy_find(_NEAR)
        assert match is not None
        assert match.answer.answer == "Six years of Python."

    async def test_a_variant_can_be_the_matching_label(self, holder: _Bank) -> None:
        await holder.save(variants=("What interests you about this role?",))
        match = await holder.answers.fuzzy_find(
            "What interests you about this position?"
        )
        assert match is not None
        assert match.answer.question == _BANKED

    async def test_a_restricted_answer_is_excluded_before_matching(
        self, holder: _Bank
    ) -> None:
        await holder.raw(
            holder.banked_answer(
                "Have you ever been convicted?", category=QuestionCategory.LEGAL
            )
        )
        assert await holder.answers.fuzzy_find("Have you ever been convicted?") is None

    async def test_a_pending_answer_is_excluded_before_matching(
        self, holder: _Bank
    ) -> None:
        await holder.raw(holder.banked_answer(_BANKED, approved=False))
        assert await holder.answers.fuzzy_find(_NEAR_EXACT) is None

    async def test_an_answer_for_another_employer_is_flagged(
        self, holder: _Bank
    ) -> None:
        await holder.save(company="Acme")
        elsewhere = await holder.answers.fuzzy_find(_NEAR_EXACT, company="Beta")
        assert elsewhere is not None
        assert elsewhere.needs_adaptation is True
        same_place = await holder.answers.fuzzy_find(_NEAR_EXACT, company="Acme")
        assert same_place is not None
        assert same_place.needs_adaptation is False


class TestFieldKindPreference:
    async def test_the_question_kind_prefers_a_record_of_the_same_kind(self) -> None:
        """The bonus is what makes a near miss answerable, and it is earned
        only when the record was taken against the same kind of control: an
        unlabelled control prefers nothing at all."""
        assert FuzzyTier().scorer.score(_BELOW_THE_BAND, _NEAR_LABEL) == pytest.approx(
            68.0, abs=0.01
        )
        preference = FuzzyTier(
            kind_preference=FieldKindPreference(bonuses={FieldKind.TEXTAREA: 10.0})
        )
        preferring = _Bank(preference)
        await preferring.save(question=_BELOW_THE_BAND, field_kind=FieldKind.TEXTAREA)
        same_kind = await preferring.answers.fuzzy_find(
            _NEAR_LABEL, field_kind=FieldKind.TEXTAREA
        )
        assert same_kind is not None
        assert same_kind.needs_adaptation is True
        other_kind = await preferring.answers.fuzzy_find(
            _NEAR_LABEL, field_kind=FieldKind.TEXT
        )
        assert other_kind is None
        unknown_kind = await preferring.answers.fuzzy_find(_NEAR_LABEL)
        assert unknown_kind is None

    async def test_the_preferred_record_outranks_an_unpreferred_one(self) -> None:
        preference = FuzzyTier(
            kind_preference=FieldKindPreference(bonuses={FieldKind.TEXTAREA: 10.0})
        )
        preferring = _Bank(preference)
        await preferring.save(question=_NEAR_LABEL, answer="Six years of Python.")
        await preferring.save(
            question=_BELOW_THE_BAND, answer="Six years.", field_kind=FieldKind.TEXTAREA
        )
        preferred = await preferring.answers.fuzzy_find(
            _NEAR, field_kind=FieldKind.TEXTAREA
        )
        assert preferred is not None
        assert preferred.answer.answer == "Six years."
        unpreferred = await preferring.answers.fuzzy_find(_NEAR)
        assert unpreferred is not None
        assert unpreferred.answer.answer == "Six years of Python."


class TestSearchTierOrder:
    async def test_a_confident_match_skips_the_embedding_call(
        self, holder: _Bank
    ) -> None:
        await holder.save(field_kind=FieldKind.TEXTAREA)
        matches = await holder.answers.search(_NEAR_EXACT)
        assert [match.answer.question for match in matches] == [_BANKED]
        assert holder.repository.search_similar_calls == 0
        assert holder.embeddings.calls == []

    async def test_a_near_match_still_reaches_semantic_retrieval(
        self, holder: _Bank
    ) -> None:
        """The tier can only ever save a call: a match it is not confident
        about leaves the ranked candidates the caller would have got."""
        await holder.save(question=_NEAR_LABEL, field_kind=FieldKind.TEXT)
        await holder.save(question=_BANKED)
        matches = await holder.answers.search(_NEAR)
        assert holder.repository.search_similar_calls == 1
        assert len(matches) == 2

    async def test_no_match_reaches_semantic_retrieval(self, holder: _Bank) -> None:
        await holder.save()
        matches = await holder.answers.search(_NOT_EVEN_CLOSE)
        assert holder.repository.search_similar_calls == 1
        assert len(matches) == 1
        assert isinstance(matches[0], BankedAnswerMatch)
