"""The sensitive-demographic guard around answer generation
(spec §20, §21).

The guard is the pipeline's security boundary for
demographics. It does two things, in order:

* **Restricted categories bypass generation entirely.**
  EEO and LEGAL questions never reach a strategy: they
  produce a user-decision placeholder, because the only
  correct answer to "what is your race?" is the one the
  candidate chooses, and the system has no basis to
  choose it for them.
* **Every produced answer is scanned.** A generated
  answer that carries demographic content - whether the
  model echoed it from a prompt-injected question or
  invented it - is replaced by the same placeholder. A
  leaked attribute must never reach an employer.

The scanner is the same `SensitiveDataScan` that guards
extraction, so the demographic vocabulary is defined in
exactly one place.
"""

from __future__ import annotations

from app.domain.application_answer.answer import (
    AnswerOrigin,
    AnswerStrategy,
    GeneratedAnswer,
)
from app.domain.application_answer.classification import (
    ApplicationQuestion,
    QuestionCategory,
)
from app.domain.candidate.sensitive_data import SensitiveDataScan

#: The only answer a restricted question ever gets. It is
#: a user decision, not a claim, so it is never grounded.
PREFER_NOT_TO_ANSWER = "Prefer not to answer"

_RESTRICTED: frozenset[QuestionCategory] = frozenset({QuestionCategory.EEO, QuestionCategory.LEGAL})

_sensitive_scanner = SensitiveDataScan()


def is_restricted(category: QuestionCategory) -> bool:
    """Whether the category may never be auto-answered."""
    return category in _RESTRICTED


def placeholder_answer(question: ApplicationQuestion) -> GeneratedAnswer:
    """The user-decision placeholder for a restricted question."""
    return GeneratedAnswer(
        question_id=question.id,
        question=question.label,
        category=question.category,
        answer=PREFER_NOT_TO_ANSWER,
        grounded=False,
        evidence_ids=(),
        confidence=0.0,
        needs_user_review=True,
        origin=AnswerOrigin.DEFAULT,
    )


class SensitiveAnswerGuard:
    """Wraps a generation strategy with the demographic guard.

    Restricted questions are answered before the strategy
    is consulted; every other answer is scanned on its way
    out. The guard is stateless: the same question always
    produces the same placeholder.
    """

    def __init__(
        self,
        inner: AnswerStrategy,
        scanner: SensitiveDataScan | None = None,
    ) -> None:
        self._inner = inner
        self._scanner = scanner or _sensitive_scanner

    async def answer(self, question: ApplicationQuestion) -> GeneratedAnswer:
        if is_restricted(question.category):
            return placeholder_answer(question)
        result = await self._inner.answer(question)
        if not self._scanner.is_clean(result.answer):
            return placeholder_answer(question)
        return result


__all__ = [
    "PREFER_NOT_TO_ANSWER",
    "SensitiveAnswerGuard",
    "is_restricted",
    "placeholder_answer",
]
