"""The unanswered-question triage queue (plan 27).

Every question the answer pipeline could not match is a small
failure with a lesson in it: a vendor asked something the bank
had no answer for, and the candidate had to type the answer
themselves. Logged per question, those failures say exactly
which answers are worth writing next - which is the loop this
module exists to close.

The rules are narrow:

* **The question text is candidate data.** It is whatever the
  vendor's form asked, which is written into the queue exactly
  as it appeared; persistence encrypts it at rest (AES-256-GCM,
  the same envelope `credentials` uses) and the plaintext
  exists only in this process, on its way to a review screen.
* **A question is logged once.** Deduplication is by
  `(candidate_id, normalized question text)`, using the same
  normalizer the answer bank matches under, so "Years of
  Python?" and "years of python" are one lesson and not two.
  The first application that asked owns the row.
* **Nothing is inferred from a question.** It carries the
  category and field type the planner saw, and an answer goes
  nowhere near the bank until the candidate writes one and
  approves it - the same gate every other banked answer passes.

No LLM, no embedding and no clock-dependent behaviour lives
here: a queue entry is a fact about a form, and the domain
decides what may be done with it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable

from app.domain.application_answer.answer_bank import normalize_question
from app.domain.application_answer.classification import QuestionCategory
from app.domain.common.ids import ApplicationId, CandidateId
from app.domain.ports import FieldKind


@dataclass(frozen=True, slots=True)
class UnmatchedQuestion:
    """One question a run could not answer on the candidate's behalf.

    `question_text` is the label the form itself carried, kept
    verbatim: it is what the candidate will recognise on the
    triage screen, and paraphrasing it would break that
    recognition. `field_type` and `category` are what the
    planner saw, so the triage screen can group and pre-fill
    rather than ask the candidate to re-describe the question.

    `application_id` is the *first* application that asked:
    the row is deduplicated across applications, so pointing
    at the newest one would rewrite history every time the
    same question recurs. `banked_at` is None until the
    candidate has answered it into the bank.
    """

    id: str
    candidate_id: CandidateId
    application_id: ApplicationId
    question_text: str
    field_type: FieldKind
    category: QuestionCategory
    created_at: datetime
    banked_at: datetime | None = None

    @property
    def normalized_question(self) -> str:
        """The canonical form the queue deduplicates under.

        The answer bank's own normalizer, reused deliberately:
        a question the bank can match is a question this queue
        should not keep asking about, and the two only agree
        on what "the same question" means if they normalize
        identically.
        """
        return normalize_question(self.question_text)

    @property
    def is_banked(self) -> bool:
        """Whether the candidate has answered this one into the bank."""
        return self.banked_at is not None


@runtime_checkable
class UnmatchedQuestionStore(Protocol):
    """Persistence for the triage queue.

    The dedupe lives in the store rather than in its callers
    because only the store can see what is already there: an
    SQL implementation enforces it with a unique constraint,
    which is the one place a race between two runs cannot
    produce two rows for one question.
    """

    async def record(self, question: UnmatchedQuestion) -> UnmatchedQuestion:
        """Store one question, or return the row an equivalent one owns.

        An equivalent row - same candidate, same normalized
        question - wins: the stored row keeps its original id,
        `application_id` and `created_at`, so re-asking a
        question adds nothing rather than moving it.
        """
        ...

    async def find(
        self, question_id: str, *, candidate_id: CandidateId
    ) -> UnmatchedQuestion | None:
        """The queue entry, or None when the candidate has no such row."""
        ...

    async def list_pending(self, candidate_id: CandidateId) -> list[UnmatchedQuestion]:
        """Every unanswered question, oldest first.

        Banked entries are absent: a question the candidate has
        answered is a solved one, and a triage list that kept
        showing it would be a list they have to ignore.
        """
        ...

    async def mark_banked(
        self, question_id: str, *, candidate_id: CandidateId, banked_at: datetime
    ) -> UnmatchedQuestion | None:
        """Record that the candidate answered this question into the bank.

        Returns the updated row, or None when the candidate has
        no such entry - the candidate scope is in the lookup,
        so a foreign id marks nothing at all.
        """
        ...


__all__ = ["UnmatchedQuestion", "UnmatchedQuestionStore"]
