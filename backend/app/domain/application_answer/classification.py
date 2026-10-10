"""Question classification (spec §19, §20).

Every question an ATS form asks is classified before anything
else happens: the category decides which strategy may answer
it, and the EEO and LEGAL categories decide that *no* strategy
may. Classification is a deterministic cascade of keyword rules
that handles the obvious cases, so the classification model is
only paid for the genuinely ambiguous remainder (cost cascade);
`QuestionClassifier` adds a cache in front of that call so a
repeated question is free too.

The EEO rule runs first and is deliberately over-broad: a
question that asks about a protected attribute - by keyword, by
phrasing, or by a demographic term the sensitive-data scanner
recognises - is EEO, because the cost of misclassifying one as
answerable (a demographic attribute reaching an employer) is
far higher than the cost of routing a technical question to a
human.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any

from app.domain.candidate.sensitive_data import SensitiveDataScan
from app.domain.common.errors import TransientError
from app.domain.common.text_norm import DEFAULT_NORMALIZER
from app.domain.ports import (
    ApplicationField,
    FieldKind,
    LLMMessage,
    LLMProvider,
    LLMPurpose,
    LLMRequest,
)


class QuestionCategory(StrEnum):
    """Every kind of question an application form asks (spec §19)."""

    PERSONAL = "personal"
    EDUCATION = "education"
    TECHNICAL = "technical"
    NUMERIC = "numeric"
    YES_NO = "yes_no"
    OPEN_ENDED = "open_ended"
    SALARY = "salary"
    WORK_AUTHORIZATION = "work_authorization"
    SPONSORSHIP = "sponsorship"
    RELOCATION = "relocation"
    REMOTE = "remote"
    EEO = "eeo"
    LEGAL = "legal"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ApplicationQuestion:
    """One question from an application form, classified.

    `field_type` is the extracted control kind (the ATS layer's
    `ApplicationField`), kept here so a strategy can use the
    control shape - a checkbox is a yes/no question even when
    its label is ambiguous.
    """

    id: str
    label: str
    category: QuestionCategory = QuestionCategory.UNKNOWN
    required: bool = False
    options: tuple[str, ...] = ()
    field_type: FieldKind = FieldKind.UNKNOWN


@dataclass(frozen=True, slots=True)
class ClassificationPrompt:
    """The LLM fallback prompt, injected by the composition root.

    The domain cannot read the prompt registry (layering
    contract), so the loaded prompt arrives as plain data.
    """

    content: str
    output_schema: dict[str, Any]
    version_label: str


#: Protected-attribute keywords. A question containing any of
#: these asks about a demographic, never about the job.
_EEO_KEYWORDS: tuple[str, ...] = (
    "race",
    "ethnicity",
    "religion",
    "gender",
    "sex",
    "disabilit",
    "veteran",
    "marital",
    "sexual orientation",
    "nationality",
    "native language",
    "pregnan",
)

#: Age and birth phrasings: "how old", "over 40", "date of
#: birth", "born in 1990".
_EEO_AGE_RE = re.compile(
    r"\b(how old|over \d+|under \d+|date of birth|year of birth|"
    r"birthday|born|age|sex)\b",
    re.I,
)

_LEGAL_KEYWORDS: tuple[str, ...] = (
    "conviction",
    "criminal",
    "arrest",
    "felony",
    "misdemeanor",
    "probation",
    "parole",
    "incarcerated",
    "background check",
    "legal history",
)

_SALARY_KEYWORDS: tuple[str, ...] = (
    "salary",
    "compensation",
    "remuneration",
    "wage",
    "pay expectation",
    "expected pay",
    "current pay",
    "pay range",
)

_WORK_AUTHORIZATION_KEYWORDS: tuple[str, ...] = (
    "authorized to work",
    "authorization to work",
    "work authorization",
    "right to work",
    "work permit",
    "eligible to work",
    "legally work",
    "legally authorized",
    "citizen",
    "citizenship",
    "national insurance",
)

_SPONSORSHIP_KEYWORDS: tuple[str, ...] = (
    "sponsorship",
    "sponsor",
    "visa",
    "h-1b",
    "h1b",
    "immigration",
)

_RELOCATION_KEYWORDS: tuple[str, ...] = ("relocat",)

_REMOTE_KEYWORDS: tuple[str, ...] = (
    "remote",
    "work from home",
    "wfh",
    "hybrid",
    "on-site",
    "onsite",
    "on site",
    "in-person",
    "in person",
    "telecommute",
)

_EDUCATION_KEYWORDS: tuple[str, ...] = (
    "education",
    "degree",
    "university",
    "college",
    "graduated",
    "graduation",
    "gpa",
    "field of study",
    "major",
    "school",
    "institution",
    "diploma",
    "bachelor",
    "master",
    "phd",
    "doctorate",
    "associate",
    "highest level",
    "qualification",
)

#: Auxiliary prefixes that make a question binary.
_YES_NO_PREFIXES: tuple[str, ...] = (
    "are you",
    "do you",
    "does ",
    "have you",
    "has ",
    "will you",
    "would you",
    "can you",
    "could you",
    "is ",
    "are ",
    "did you",
    "was ",
    "were ",
    "should you",
    "may you",
)

_NUMERIC_KEYWORDS: tuple[str, ...] = (
    "how many",
    "how much",
    "number of",
    "how long",
    "years of",
    "years with",
    "years experience",
    "years' experience",
)

_TECHNICAL_KEYWORDS: tuple[str, ...] = (
    "technolog",
    "tech stack",
    "tools",
    "framework",
    "programming",
    "language",
    "stack",
    "technical",
    "skill",
    "proficient",
    "familiar with",
    "experience with",
    "experience in",
    "platform",
    "library",
    "database",
    "cloud",
)

_PERSONAL_KEYWORDS: tuple[str, ...] = (
    "name",
    "email",
    "e-mail",
    "phone",
    "mobile",
    "telephone",
    "address",
    "contact",
    "linkedin",
    "portfolio",
    "website",
    "github",
    "title",
    "headline",
    "location",
    "city",
    "country",
    "zip",
    "postal",
)

_OPEN_ENDED_KEYWORDS: tuple[str, ...] = (
    "why",
    "describe",
    "tell us",
    "explain",
    "what is your",
    "what are your",
    "how do you",
    "what would you",
    "share",
    "walk me",
    "what is",
    "what are",
    "how does",
    "how do",
)

_YES_NO_OPTIONS = frozenset({"yes", "no", "y", "n", "true", "false"})

_sensitive_scanner = SensitiveDataScan()


def classify_question(
    label: str,
    *,
    options: tuple[str, ...] = (),
    field_type: FieldKind = FieldKind.UNKNOWN,
) -> QuestionCategory:
    """Classify one question label with deterministic rules."""
    text = label.strip().casefold()
    if not text:
        return QuestionCategory.UNKNOWN
    for rule, category in _CASCADE:
        if rule(text, options, field_type):
            return category
    return QuestionCategory.UNKNOWN


def question_from_field(field: ApplicationField) -> ApplicationQuestion:
    """Classify an extracted `ApplicationField`."""
    return ApplicationQuestion(
        id=field.field_id,
        label=field.label,
        category=classify_question(field.label, options=field.options, field_type=field.kind),
        required=field.required,
        options=field.options,
        field_type=field.kind,
    )


class QuestionClassifier:
    """Deterministic-first classifier with an LLM fallback.

    The cascade is the cost cascade: the deterministic rules
    are free, the cache makes a repeated question free, and the
    model is only consulted for questions the keyword rules
    cannot classify. Its answer is accepted only when it names
    a known category - anything else stays `UNKNOWN`, which no
    strategy answers, so an unclassifiable question is the
    candidate's decision rather than a guess.
    """

    def __init__(self, llm: LLMProvider, prompt: ClassificationPrompt) -> None:
        self._llm = llm
        self._prompt = prompt
        #: Decisions already made, keyed by the whole question. The key
        #: carries the options and the control kind as well as the label,
        #: because the same wording over different options is a different
        #: question and must be decided on its own.
        self._cache: dict[tuple[str, tuple[str, ...], FieldKind], QuestionCategory] = {}

    async def classify(self, question: ApplicationQuestion) -> ApplicationQuestion:
        key = _cache_key(question)
        cached = self._cache.get(key)
        if cached is not None:
            return replace(question, category=cached)
        deterministic = classify_question(
            question.label, options=question.options, field_type=question.field_type
        )
        if deterministic is not QuestionCategory.UNKNOWN:
            self._cache[key] = deterministic
            return replace(question, category=deterministic)
        response = await self._llm.complete_structured(
            LLMRequest(
                purpose=LLMPurpose.CLASSIFICATION,
                messages=[
                    LLMMessage(role="system", content=self._prompt.content),
                    LLMMessage(role="user", content=question.label),
                ],
                prompt_version=self._prompt.version_label,
            ),
            self._prompt.output_schema,
        )
        if response.parsed is None:
            raise TransientError("question classification returned no parsable JSON")
        category = _coerce_category(response.parsed.get("category"))
        self._cache[key] = category
        return replace(question, category=category)


def _cache_key(question: ApplicationQuestion) -> tuple[str, tuple[str, ...], FieldKind]:
    """The identity of a classification decision: same question, same answer."""
    return (
        DEFAULT_NORMALIZER.normalize(question.label),
        tuple(question.options),
        question.field_type,
    )


def _coerce_category(raw: Any) -> QuestionCategory:
    """Accept an enum member, value or name; unknown stays UNKNOWN."""
    if isinstance(raw, QuestionCategory):
        return raw
    text = str(raw).strip()
    for member in QuestionCategory:
        if text == member.value or text.upper() == member.name:
            return member
    return QuestionCategory.UNKNOWN


def _is_eeo(text: str, _options: tuple[str, ...], _field_type: FieldKind) -> bool:
    """A protected-attribute question, by keyword, phrasing or scan."""
    if any(keyword in text for keyword in _EEO_KEYWORDS):
        return True
    if _EEO_AGE_RE.search(text) is not None:
        return True
    return bool(_sensitive_scanner.scan(text))


def _is_legal(text: str, _options: tuple[str, ...], _field_type: FieldKind) -> bool:
    return any(keyword in text for keyword in _LEGAL_KEYWORDS)


def _is_salary(text: str, _options: tuple[str, ...], _field_type: FieldKind) -> bool:
    return any(keyword in text for keyword in _SALARY_KEYWORDS)


def _is_work_authorization(text: str, _options: tuple[str, ...], _field_type: FieldKind) -> bool:
    return any(keyword in text for keyword in _WORK_AUTHORIZATION_KEYWORDS)


def _is_sponsorship(text: str, _options: tuple[str, ...], _field_type: FieldKind) -> bool:
    return any(keyword in text for keyword in _SPONSORSHIP_KEYWORDS)


def _is_relocation(text: str, _options: tuple[str, ...], _field_type: FieldKind) -> bool:
    return any(keyword in text for keyword in _RELOCATION_KEYWORDS)


def _is_remote(text: str, _options: tuple[str, ...], _field_type: FieldKind) -> bool:
    return any(keyword in text for keyword in _REMOTE_KEYWORDS)


def _is_education(text: str, _options: tuple[str, ...], _field_type: FieldKind) -> bool:
    return any(keyword in text for keyword in _EDUCATION_KEYWORDS)


def _is_yes_no(text: str, options: tuple[str, ...], field_type: FieldKind) -> bool:
    if field_type in (FieldKind.CHECKBOX, FieldKind.RADIO):
        return True
    normalized_options = tuple(option.strip().casefold() for option in options)
    if normalized_options and all(option in _YES_NO_OPTIONS for option in normalized_options):
        return True
    return any(text.startswith(prefix) for prefix in _YES_NO_PREFIXES)


def _is_numeric(text: str, _options: tuple[str, ...], _field_type: FieldKind) -> bool:
    if any(keyword in text for keyword in _NUMERIC_KEYWORDS):
        return True
    return text.startswith("years") or text.startswith("year ")


def _is_technical(text: str, _options: tuple[str, ...], _field_type: FieldKind) -> bool:
    return any(keyword in text for keyword in _TECHNICAL_KEYWORDS)


def _is_personal(text: str, _options: tuple[str, ...], _field_type: FieldKind) -> bool:
    return any(keyword in text for keyword in _PERSONAL_KEYWORDS)


def _is_open_ended(text: str, _options: tuple[str, ...], field_type: FieldKind) -> bool:
    if any(keyword in text for keyword in _OPEN_ENDED_KEYWORDS):
        return True
    return field_type is FieldKind.TEXTAREA


#: A rule tests the folded label (plus the field's
#: shape) and decides whether its category applies.
_Rule = Callable[[str, tuple[str, ...], FieldKind], bool]

#: The cascade, in safety order: demographic and
#: legal questions are caught first so they can
#: never fall through to an answerable category,
#: then logistics, then form.
_CASCADE: tuple[tuple[_Rule, QuestionCategory], ...] = (
    (_is_eeo, QuestionCategory.EEO),
    (_is_legal, QuestionCategory.LEGAL),
    (_is_salary, QuestionCategory.SALARY),
    (_is_work_authorization, QuestionCategory.WORK_AUTHORIZATION),
    (_is_sponsorship, QuestionCategory.SPONSORSHIP),
    (_is_relocation, QuestionCategory.RELOCATION),
    (_is_remote, QuestionCategory.REMOTE),
    (_is_education, QuestionCategory.EDUCATION),
    (_is_yes_no, QuestionCategory.YES_NO),
    (_is_numeric, QuestionCategory.NUMERIC),
    (_is_technical, QuestionCategory.TECHNICAL),
    (_is_personal, QuestionCategory.PERSONAL),
    (_is_open_ended, QuestionCategory.OPEN_ENDED),
)


__all__ = [
    "ApplicationQuestion",
    "ClassificationPrompt",
    "QuestionCategory",
    "QuestionClassifier",
    "classify_question",
    "question_from_field",
]
