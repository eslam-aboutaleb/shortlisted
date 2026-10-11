"""The unmatched-question record, as persistence sees it.

One row of `unmatched_questions`: a question a form asked and
the answer pipeline could not match. The record carries the
plaintext; the repository seals `question_text` into an
AES-256-GCM envelope on the way in and opens it on the way
out, exactly as `credentials` does, so nothing above the
repository ever sees a stored envelope.

`normalized_question` is the one column stored in the clear,
and it is not the question: it is the canonical form the
answer bank's normalizer produces, which is what the unique
constraint deduplicates on and what an operator grepping the
table would match on.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.domain.application_answer.answer_bank import normalize_question


@dataclass(frozen=True, slots=True)
class UnmatchedQuestionRecord:
    """One queued question, persisted."""

    id: str
    candidate_id: str
    application_id: str
    question_text: str
    normalized_question: str
    field_type: str
    category: str
    created_at: datetime
    banked_at: datetime | None = None


def normalized_of(question_text: str) -> str:
    """The dedupe key for a question, through the bank's normalizer."""
    return normalize_question(question_text)


__all__ = ["UnmatchedQuestionRecord", "normalized_of"]
