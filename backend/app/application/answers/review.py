"""The optional review loop: judge, revise, re-validate (plan 32).

Why this is a loop rather than a step: the answer a human reads is the one the
model produced first, and a first draft is where an unsupported sentence
survives. The loop gives the model one bounded chance to fix its own work with
the evidence in front of it, and then puts the fix through the same
`TruthfulnessValidator` gate the original passed. A revision is not trusted
because it came from a stricter prompt - it is checked, and a revision that
fails the check is discarded rather than sent.

Every failure closes the same way. A judge that is unreachable, a judge that
answers outside its schema, a revision the validator blocks, and a revision
budget that ran out all return the last answer that actually passed the gate,
flagged `needs_user_review`. In each case the mechanism failed, not the
candidate, and the decision is a human's; an answer that reached an employer
unread because a judge timed out is the failure this design exists to prevent.

Default-off and injected, never constructed here: the application layer does
not read settings, and a disabled loop is a loop that was never built.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Protocol

from app.agents.reviewer import ReviewerAgent
from app.application.answers.validate import TruthfulnessValidator
from app.domain.application_answer.answer import GeneratedAnswer
from app.domain.candidate.career import CareerFact
from app.domain.common.errors import PermanentError, TransientError

#: What a review step can fail with. The gateway classifies a provider failure
#: as one of these two, and `complete_structured` raises `PermanentError` for
#: output that does not satisfy the schema. Anything else - a missing model
#: role, a bug - propagates: folding a wiring fault into "the answer needs
#: review" would hide the fault and still cost the candidate their answer.
_REVIEW_FAILURES = (PermanentError, TransientError)


class ReviewOutcome(StrEnum):
    """The one outcome a finished review reports.

    `accepted` and `revised` both mean the answer cleared the threshold. The
    difference is which text the reviewer is reading - the draft as generated,
    or a revision of it. The other three mean the answer was never cleared,
    and all of them are flagged for review.
    """

    ACCEPTED = "accepted"
    REVISED = "revised"
    FAILED_TRUTHFULNESS = "failed_truthfulness"
    EXHAUSTED = "exhausted"
    DISABLED = "disabled"


@dataclass(frozen=True, slots=True)
class ReviewLoopResult:
    """The answer the pipeline continues with, and how it got there."""

    answer: GeneratedAnswer
    outcome: ReviewOutcome
    #: Judgments performed, so the cost of a review is in the result and not
    #: only in the metric.
    iterations: int


class ReviewMetricsEmitter(Protocol):
    def emit(self, outcome: ReviewOutcome) -> None: ...


def _noop_emitter() -> ReviewMetricsEmitter:
    class _Noop:
        def emit(self, outcome: ReviewOutcome) -> None:
            pass

    return _Noop()


class ReviewLoop:
    """Judges an answer, and revises it at most `max_revisions` times."""

    def __init__(
        self,
        reviewer: ReviewerAgent,
        truthfulness: TruthfulnessValidator,
        *,
        enabled: bool = False,
        max_revisions: int = 3,
        score_threshold: int = 7,
        emitter: ReviewMetricsEmitter | None = None,
    ) -> None:
        self._reviewer = reviewer
        self._truthfulness = truthfulness
        self._enabled = enabled
        self._max_revisions = max_revisions
        self._score_threshold = score_threshold
        self._emitter = emitter or _noop_emitter()

    async def review(  # noqa: PLR0911 - one early return per outcome
        self,
        answer: GeneratedAnswer,
        facts: tuple[CareerFact, ...],
    ) -> ReviewLoopResult:
        """Review `answer`, and return the one that should reach the reviewer.

        Exactly one terminal outcome is emitted per call: the outcome of the
        answer as it stands when the loop stops, never one per revision.
        """
        if not self._enabled:
            return self._finish(answer, ReviewOutcome.DISABLED, iterations=0)

        current = answer
        last_valid = answer
        iterations = 0
        revisions = 0
        while True:
            iterations += 1
            try:
                judgment = await self._reviewer.review(
                    question=current.question,
                    draft_answer=current.answer,
                    facts=facts,
                )
            except _REVIEW_FAILURES:
                return self._fail_closed(last_valid, ReviewOutcome.EXHAUSTED, iterations=iterations)

            if judgment.score >= self._score_threshold:
                cleared = ReviewOutcome.ACCEPTED if revisions == 0 else ReviewOutcome.REVISED
                return self._finish(current, cleared, iterations=iterations)

            if revisions >= self._max_revisions:
                return self._fail_closed(last_valid, ReviewOutcome.EXHAUSTED, iterations=iterations)

            revised_text = judgment.revised_answer.strip()
            if not revised_text or revised_text == current.answer:
                # A low score with nothing to change is a judge that cannot
                # help. Judging the same text again returns the same score, so
                # the loop stops rather than spending the budget on a tie.
                return self._fail_closed(last_valid, ReviewOutcome.EXHAUSTED, iterations=iterations)

            candidate = replace(current, answer=revised_text)
            try:
                report = await self._truthfulness.validate(candidate)
            except _REVIEW_FAILURES:
                return self._fail_closed(last_valid, ReviewOutcome.EXHAUSTED, iterations=iterations)
            if not report.valid:
                # The revision invented something. The answer it would have
                # replaced is kept: an unverifiable rewrite is worse than an
                # unimproved draft.
                return self._fail_closed(
                    last_valid, ReviewOutcome.FAILED_TRUTHFULNESS, iterations=iterations
                )
            current = candidate
            last_valid = candidate
            revisions += 1

    def _fail_closed(
        self, answer: GeneratedAnswer, outcome: ReviewOutcome, *, iterations: int
    ) -> ReviewLoopResult:
        """The last answer that passed the gate, flagged for the human.

        The flag is set on every fail-closed path, including the one where the
        answer text never changed: the mechanism, not the text, is what failed.
        """
        return self._finish(replace(answer, needs_user_review=True), outcome, iterations=iterations)

    def _finish(
        self, answer: GeneratedAnswer, outcome: ReviewOutcome, *, iterations: int
    ) -> ReviewLoopResult:
        """Record the one outcome this review ended on, and return with it."""
        self._emitter.emit(outcome)
        return ReviewLoopResult(answer=answer, outcome=outcome, iterations=iterations)


__all__ = [
    "ReviewLoop",
    "ReviewLoopResult",
    "ReviewMetricsEmitter",
    "ReviewOutcome",
]
