"""The unanswered-question triage queue, as a use case (plan 27).

A run that could not answer a question pauses for the candidate,
answers it, and finishes. The lesson outlasts the run: the same
vendor asks the same question next time, and the candidate types
the same answer again. This use case is where that stops - it
lists the questions a candidate still owes an answer to, and
turns one into a banked answer.

Two rules carry the whole design:

* **The answer is the candidate's, or it is not banked.** There
  is no wording the system could supply: the question was
  unanswered precisely because nothing in the CV answered it.
  `bank_one` takes the text the candidate wrote and puts it
  through `AnswerBank.save` with `approved=True`, so it meets
  the same gates every other banked answer meets - the
  restricted-category refusal and the sensitive-data scan - and
  a refusal leaves the question in the queue for another try.
* **Banking marks the question, it does not delete it.** The
  entry keeps its row with `banked_at` set, so the one question
  a candidate answered stops appearing in the list without the
  history of what they were asked disappearing with it.
"""

from __future__ import annotations

from collections.abc import Sequence

from app.domain.application_answer.answer_bank import AnswerBank, BankedAnswer
from app.domain.application_answer.unmatched import (
    UnmatchedQuestion,
    UnmatchedQuestionStore,
)
from app.domain.common.clock import Clock
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId


class UnansweredQuestionTriage:
    """The queue's reads and its one write, scoped to one candidate."""

    def __init__(
        self,
        *,
        store: UnmatchedQuestionStore,
        bank: AnswerBank,
        clock: Clock,
        candidate_id: CandidateId,
    ) -> None:
        self._store = store
        self._bank = bank
        self._clock = clock
        self._candidate_id = candidate_id

    @property
    def candidate_id(self) -> CandidateId:
        """The candidate every answer in this queue belongs to."""
        return self._candidate_id

    async def list_pending(self) -> list[UnmatchedQuestion]:
        """Every question this candidate still owes an answer to."""
        return await self._store.list_pending(self._candidate_id)

    async def bank_one(
        self,
        question_id: str,
        *,
        answer: str,
        variants: Sequence[str] = (),
    ) -> tuple[BankedAnswer, UnmatchedQuestion]:
        """Bank the candidate's answer for one queued question.

        Returns the banked answer and the queue entry it closed. The
        bank's gates decide what may be stored: a restricted category
        (spec §32's EEO/LEGAL) or a sensitive-looking answer is refused
        by `AnswerBank.save`, the question stays in the queue, and the
        refusal's message is the reason.
        """
        entry = await self._waiting_for(question_id)
        if not answer.strip():
            raise PermanentError(
                "the answer must be the candidate's own words",
                details={"question_id": question_id},
            )
        saved = await self._bank.save(
            question=entry.question_text,
            answer=answer,
            category=entry.category,
            field_kind=entry.field_type,
            variants=tuple(variants),
            approved=True,
        )
        marked = await self._store.mark_banked(
            question_id,
            candidate_id=self._candidate_id,
            banked_at=self._clock.now(),
        )
        if marked is None:  # pragma: no cover - `_waiting_for` guarantees the row
            raise PermanentError(
                "the triage entry disappeared before it could be banked",
                details={"question_id": question_id},
            )
        return saved, marked

    async def _waiting_for(self, question_id: str) -> UnmatchedQuestion:
        """The entry, or a refusal that says which of the two faults it is.

        A question the candidate already banked is not a second question
        to answer: re-banking it would write the same answer twice and
        move the row's `banked_at` to a later instant, so it is refused
        by name. An id that is not in the candidate's queue at all is
        refused the same way, which keeps a foreign id from reading as a
        candidate's own pending question.
        """
        entry = await self._store.find(question_id, candidate_id=self._candidate_id)
        if entry is None or entry.is_banked:
            raise PermanentError(
                "no unanswered question with this id is waiting in the queue",
                details={"question_id": question_id},
            )
        return entry


__all__ = ["UnansweredQuestionTriage"]
