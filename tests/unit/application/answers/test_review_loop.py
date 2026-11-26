"""The review loop: judge, revise, re-validate (plan 32).

The loop is the only place an answer can be rewritten after it was generated,
so the properties pinned here are the ones that keep that power safe:

* a low score buys one revision, and the revision is re-validated with the
  same `TruthfulnessValidator` gate the draft passed - a revision is not
  trusted because it came from a stricter prompt;
* a revision that fails the gate is discarded and the last valid answer is
  kept: an unverifiable rewrite is worse than an unimproved draft;
* every failure path returns `needs_user_review=True`, because in all of them
  the mechanism failed rather than the candidate;
* a disabled loop makes no LLM call at all, so the default path costs nothing;
* exactly one metric outcome is emitted per call, so a counter that counts
  outcomes per answer does not count a loop's internals.

Each test scripts the conversation the loop has with the gateway: one queued
response per call, reviewer and validator interleaved in the order the loop
makes them.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from app.agents.reviewer import ReviewerAgent
from app.agents.reviewer.schemas import ReviewResult
from app.application.answers.review import (
    ReviewLoop,
    ReviewOutcome,
)
from app.application.answers.validate import TruthfulnessValidator
from app.domain.application_answer.answer import AnswerOrigin, GeneratedAnswer
from app.domain.application_answer.classification import QuestionCategory
from app.domain.candidate.career import (
    CareerFact,
    CareerKnowledgeBase,
    EvidenceKind,
    EvidenceSpan,
    FactCategory,
)
from app.domain.common.errors import PermanentError, TransientError
from app.domain.common.ids import CandidateId, FactId
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider

pytestmark = pytest.mark.unit

_CANDIDATE = CandidateId("test-candidate")
_QUESTION = "Describe your experience?"
_DRAFT = "I built RAG services with FastAPI on Google Cloud Platform."
_REVISED = "I built RAG services with FastAPI and Google Cloud Platform for six years."
_UNSUPPORTED = "I ran production Kubernetes clusters for five years."

#: The fact the synthetic validator can actually map a claim onto:
#: "built RAG services with FastAPI" clears `SUPPORT_THRESHOLD` against it,
#: and "ran production Kubernetes clusters" maps to nothing.
_FACT = CareerFact(
    id=FactId("fact-1"),
    candidate_id=_CANDIDATE,
    category=FactCategory.EXPERIENCE,
    title="Backend Engineer",
    organization="Northwind Data",
    description="Built RAG services with FastAPI on Google Cloud Platform",
    evidence=(
        EvidenceSpan(
            source_id="resume-1",
            source_kind=EvidenceKind.CV_TEXT,
            start=0,
            end=47,
            excerpt="Built RAG services with FastAPI on Google Cloud Platform",
        ),
    ),
)
_FACTS = (_FACT,)


@dataclass
class _RecordingEmitter:
    """An emitter that remembers, so the count can be asserted."""

    outcomes: list[ReviewOutcome] = field(default_factory=list)

    def emit(self, outcome: ReviewOutcome) -> None:
        self.outcomes.append(outcome)


def _answer(text: str = _DRAFT) -> GeneratedAnswer:
    return GeneratedAnswer(
        question_id="q1",
        question=_QUESTION,
        category=QuestionCategory.OPEN_ENDED,
        answer=text,
        grounded=True,
        evidence_ids=("fact-1",),
        origin=AnswerOrigin.GENERATED,
    )


def _judgment(score: int, revised_answer: str = _REVISED) -> dict[str, object]:
    return {
        "score": score,
        "claims": [
            {
                "text": "built RAG services with FastAPI",
                "verdict": "supported",
                "evidence_id": "fact-1",
            }
        ],
        "revised_answer": revised_answer,
        "iterations": 1,
    }


def _judge(
    fake_llm: FakeLLMProvider, score: int, revised_answer: str = _REVISED
) -> None:
    """Queue one judgment for the next reviewer call."""
    fake_llm.when(purpose="reviewer", prompt_version="reviewer@v1").then(
        _judgment(score, revised_answer)
    )


def _validate(fake_llm: FakeLLMProvider, *claims: str) -> None:
    """Queue one claim extraction for the next validator call."""
    fake_llm.when(purpose="validation", prompt_version="validation@v1").then(
        {"claims": list(claims)}
    )


def _loop(
    fake_llm: FakeLLMProvider,
    *,
    enabled: bool = True,
    max_revisions: int = 3,
    score_threshold: int = 7,
) -> tuple[ReviewLoop, _RecordingEmitter]:
    emitter = _RecordingEmitter()
    knowledge = CareerKnowledgeBase(candidate_id=_CANDIDATE, facts=_FACTS)
    loop = ReviewLoop(
        ReviewerAgent(fake_llm),
        TruthfulnessValidator(fake_llm, knowledge),
        enabled=enabled,
        max_revisions=max_revisions,
        score_threshold=score_threshold,
        emitter=emitter,
    )
    return loop, emitter


class TestALowScoreBuysOneRevision:
    async def test_one_revision_clears_the_threshold(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        _judge(fake_llm, 4, _REVISED)
        _validate(fake_llm, "built RAG services with FastAPI")
        _judge(fake_llm, 9, _REVISED)
        loop, emitter = _loop(fake_llm)

        result = await loop.review(_answer(), _FACTS)

        assert result.answer.answer == _REVISED
        assert result.answer.needs_user_review is False
        assert result.outcome is ReviewOutcome.REVISED
        assert result.iterations == 2
        assert len(fake_llm.calls_for("reviewer")) == 2
        assert len(fake_llm.calls_for("validation")) == 1
        assert emitter.outcomes == [ReviewOutcome.REVISED]

    async def test_a_draft_that_clears_the_threshold_is_returned_untouched(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        _judge(fake_llm, 9, _DRAFT)
        loop, emitter = _loop(fake_llm)

        result = await loop.review(_answer(), _FACTS)

        assert result.answer.answer == _DRAFT
        assert result.outcome is ReviewOutcome.ACCEPTED
        assert result.iterations == 1
        # No revision means no validator call: the gate already ran on the
        # draft upstream, and paying for it twice is cost for nothing.
        assert fake_llm.call_count == 1
        assert emitter.outcomes == [ReviewOutcome.ACCEPTED]

    async def test_a_judge_that_cannot_improve_the_answer_stops(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        """A low score with the draft returned unchanged is a tie.

        Judging the same text again returns the same score, so the loop stops
        and hands the answer to a human instead of spending the budget on it.
        """
        _judge(fake_llm, 4, _DRAFT)
        loop, emitter = _loop(fake_llm)

        result = await loop.review(_answer(), _FACTS)

        assert result.answer.answer == _DRAFT
        assert result.answer.needs_user_review is True
        assert result.outcome is ReviewOutcome.EXHAUSTED
        assert result.iterations == 1
        assert fake_llm.call_count == 1
        assert emitter.outcomes == [ReviewOutcome.EXHAUSTED]


class TestTheRevisionBudgetEnds:
    async def test_still_low_after_the_budget_stops_for_review(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        _judge(fake_llm, 4, _REVISED)
        _validate(fake_llm, "built RAG services with FastAPI")
        _judge(fake_llm, 5, f"{_REVISED} (second)")
        _validate(fake_llm, "built RAG services with FastAPI")
        loop, emitter = _loop(fake_llm, max_revisions=1)

        result = await loop.review(_answer(), _FACTS)

        assert result.answer.needs_user_review is True
        # The last answer that passed the gate is kept: not the draft, and not
        # the revision that never cleared the threshold.
        assert result.answer.answer == _REVISED
        assert result.outcome is ReviewOutcome.EXHAUSTED
        assert result.iterations == 2
        assert len(fake_llm.calls_for("reviewer")) == 2
        assert emitter.outcomes == [ReviewOutcome.EXHAUSTED]


class TestARevisionIsReValidated:
    async def test_a_revision_that_fails_the_gate_is_discarded(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        """The rewrite invented something, so the draft is what stays.

        The whole point of routing a revision back through the validator: a
        stricter prompt is still a model, and this is the answer that says so.
        """
        _judge(fake_llm, 4, _UNSUPPORTED)
        _validate(fake_llm, "ran production Kubernetes clusters")
        loop, emitter = _loop(fake_llm)

        result = await loop.review(_answer(), _FACTS)

        assert result.answer.answer == _DRAFT
        assert result.answer.needs_user_review is True
        assert result.outcome is ReviewOutcome.FAILED_TRUTHFULNESS
        assert result.iterations == 1
        assert emitter.outcomes == [ReviewOutcome.FAILED_TRUTHFULNESS]

    async def test_a_rejected_revision_keeps_the_earlier_valid_one(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        """Two revisions: the first is kept, the second is not.

        Pins "the last valid answer" rather than "the draft" - after a good
        revision the answer has already improved, and a later failure must not
        undo that.
        """
        _judge(fake_llm, 4, _REVISED)
        _validate(fake_llm, "built RAG services with FastAPI")
        _judge(fake_llm, 5, _UNSUPPORTED)
        _validate(fake_llm, "ran production Kubernetes clusters")
        loop, _emitter = _loop(fake_llm, max_revisions=3)

        result = await loop.review(_answer(), _FACTS)

        assert result.answer.answer == _REVISED
        assert result.answer.needs_user_review is True
        assert result.outcome is ReviewOutcome.FAILED_TRUTHFULNESS
        assert result.iterations == 2


class TestFailuresCloseOnTheHuman:
    async def test_a_gateway_error_fails_closed(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        fake_llm.when(purpose="reviewer", prompt_version="reviewer@v1").raises(
            TransientError("gateway unreachable")
        )
        loop, emitter = _loop(fake_llm)

        result = await loop.review(_answer(), _FACTS)

        assert result.answer.answer == _DRAFT
        assert result.answer.needs_user_review is True
        assert result.outcome is ReviewOutcome.EXHAUSTED
        assert emitter.outcomes == [ReviewOutcome.EXHAUSTED]

    async def test_a_schema_violation_fails_closed(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        fake_llm.when(purpose="reviewer", prompt_version="reviewer@v1").raises(
            PermanentError("reviewer schema violation: 1 error(s)")
        )
        loop, emitter = _loop(fake_llm)

        result = await loop.review(_answer(), _FACTS)

        assert result.answer.needs_user_review is True
        assert result.outcome is ReviewOutcome.EXHAUSTED
        assert emitter.outcomes == [ReviewOutcome.EXHAUSTED]

    async def test_an_invented_evidence_id_fails_closed(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        """The agent's deterministic check is the loop's first defence.

        Without it a fabricated citation would merely score the answer low, and
        the loop would spend its budget revising an answer whose problem was
        the judge's own provenance.
        """
        fake_llm.when(purpose="reviewer", prompt_version="reviewer@v1").then(
            {
                "score": 4,
                "claims": [
                    {
                        "text": "ran production Kubernetes clusters",
                        "verdict": "supported",
                        "evidence_id": "fact-does-not-exist",
                    }
                ],
                "revised_answer": _REVISED,
                "iterations": 1,
            }
        )
        loop, emitter = _loop(fake_llm)

        result = await loop.review(_answer(), _FACTS)

        assert result.answer.needs_user_review is True
        assert result.outcome is ReviewOutcome.EXHAUSTED
        assert emitter.outcomes == [ReviewOutcome.EXHAUSTED]

    async def test_a_truthfulness_failure_of_the_validator_itself_fails_closed(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        """The validator is an LLM call too, and it can fail.

        A validator that cannot extract claims has not passed the answer, so
        the loop flags the answer rather than waving it through.
        """
        fake_llm.when(purpose="reviewer", prompt_version="reviewer@v1").then(
            _judgment(4, _REVISED)
        )
        fake_llm.when(purpose="validation", prompt_version="validation@v1").raises(
            TransientError("claim extraction unreachable")
        )
        loop, emitter = _loop(fake_llm)

        result = await loop.review(_answer(), _FACTS)

        assert result.answer.answer == _DRAFT
        assert result.answer.needs_user_review is True
        assert result.outcome is ReviewOutcome.EXHAUSTED
        assert emitter.outcomes == [ReviewOutcome.EXHAUSTED]


class TestDisabled:
    async def test_a_disabled_loop_makes_no_call_and_changes_nothing(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        loop, emitter = _loop(fake_llm, enabled=False)
        answer = _answer()

        result = await loop.review(answer, _FACTS)

        assert result.answer is answer
        assert result.outcome is ReviewOutcome.DISABLED
        assert result.iterations == 0
        assert fake_llm.call_count == 0
        assert emitter.outcomes == [ReviewOutcome.DISABLED]


class TestTheOutcomeIsCountedOnce:
    async def test_exactly_one_outcome_per_review(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        _judge(fake_llm, 4, _REVISED)
        _validate(fake_llm, "built RAG services with FastAPI")
        _judge(fake_llm, 4, f"{_REVISED} (second)")
        _validate(fake_llm, "built RAG services with FastAPI")
        _judge(fake_llm, 9, _REVISED)
        loop, emitter = _loop(fake_llm, max_revisions=2)

        result = await loop.review(_answer(), _FACTS)

        # Three judgments, two revisions, one outcome. A counter that also
        # received a `revised` per revision would report the loop's internals
        # as if they were answers.
        assert result.iterations == 3
        assert result.outcome is ReviewOutcome.REVISED
        assert emitter.outcomes == [ReviewOutcome.REVISED]

    def test_the_outcome_vocabulary_is_the_one_the_metric_declares(self) -> None:
        """The metric's label is a bounded vocabulary, and this is it."""
        assert {outcome.value for outcome in ReviewOutcome} == {
            "accepted",
            "revised",
            "failed_truthfulness",
            "exhausted",
            "disabled",
        }


class TestTheSchema:
    def test_a_revision_round_trips_through_the_strict_schema(self) -> None:
        parsed = ReviewResult.model_validate(_judgment(4))
        assert parsed.revised_answer == _REVISED
        assert parsed.claims[0].evidence_id == "fact-1"
