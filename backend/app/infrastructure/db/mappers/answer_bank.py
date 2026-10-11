"""The banked-answer record, as persistence sees it.

One row of `answer_bank`: a question, the approved answer to
it, and everything the domain needs to serve it again - the
other ways of asking the same question, whether the candidate
approved it, the employer it was written for, and the career
facts it was grounded in.

Two vocabularies meet here and neither is translated silently:

* `category` is the `QuestionCategory` value, stored as-is;
* `question_type` is the column's name for the control kind,
  which is the `FieldKind` value with one mapping decision -
  "no kind recorded" is stored as `UNKNOWN`, because the
  column is `NOT NULL` and a `FieldKind` of `None` means
  exactly that. The fuzzy tier prefers no kind either way,
  so nothing is lost that anything reads.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.domain.application_answer.answer_bank import normalize_question

#: The column value a record with no field kind is stored under.
NO_FIELD_KIND = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class AnswerBankRecord:
    """One banked answer, persisted."""

    id: str
    candidate_id: str
    question: str
    answer: str
    category: str
    variants: tuple[str, ...] = ()
    approved_at: datetime | None = None
    evidence_ids: tuple[str, ...] = ()
    is_preferred: bool = False
    is_eeo: bool = False
    company: str | None = None
    times_used: int = 0
    #: The control kind, in the column's vocabulary. `None` when no kind
    #: was recorded, stored and read back as `NO_FIELD_KIND`.
    question_type: str = NO_FIELD_KIND
    embedding: tuple[float, ...] | None = None

    @property
    def normalized_question(self) -> str:
        """The canonical form the bank matches under."""
        return normalize_question(self.question)


def normalized_of(question: str) -> str:
    """The dedupe key for a banked question, through the bank's normalizer."""
    return normalize_question(question)


__all__ = ["NO_FIELD_KIND", "AnswerBankRecord", "normalized_of"]
