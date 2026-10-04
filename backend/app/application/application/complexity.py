"""Application complexity estimation (spec §28).

An application is not equally hard to get through, and the cost of
the hardest ones is the user's time: an account to create, an OTP to
fetch, a CAPTCHA to solve by hand, a take-home to write. This
module turns what is already known about a posting - the extracted
form metadata plus the signals the ATS adapter saw - into one
deterministic 1-5 number, so the pipeline can decide *before opening
a browser* whether the candidate ever wanted to be considered for
this application.

Two properties are load-bearing:

* **Deterministic.** The same form and the same signals always
  produce the same score. A score that moved between two identical
  runs would make `complexity_ceiling` a lottery.
* **Bounded.** The raw weights sum well past five and are clamped,
  so adding a signal can never make the scale drift.

The score is compared against `SearchPreferences.complexity_ceiling`
through the three-band `Complexity` vocabulary the preferences
already use. The ceiling check raises rather than filters, because it
is invoked after discovery has already chosen the job: a refusal
here must name the job, never silently drop it.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from app.domain.application_answer.classification import QuestionCategory, question_from_field
from app.domain.common.errors import PermanentError
from app.domain.common.text_norm import DEFAULT_NORMALIZER
from app.domain.job_search.preferences import Complexity as ComplexityBand
from app.domain.job_search.preferences import SearchPreferences
from app.domain.ports import ApplicationField, ApplicationForm, FieldKind, ValidationRuleKind
from app.domain.ports import Complexity as AssessmentKind

#: The scale is 1-5: 1 is a single short form, 5 is a multi-stage
#: flow the candidate must complete largely by hand.
MIN_COMPLEXITY: Final[int] = 1
MAX_COMPLEXITY: Final[int] = 5

#: Field-count thresholds, each one above which the score rises.
_FIELD_COUNT_TIERS: Final[tuple[int, ...]] = (10, 25)
#: Page-count thresholds, each one above which the score rises.
_PAGE_COUNT_TIERS: Final[tuple[int, ...]] = (1, 3)

#: A control asking for at least this many characters is a long-form
#: answer: it cannot be produced by filling in a form field, it needs
#: a paragraph the candidate has to think about.
LONG_FORM_MIN_CHARS: Final[int] = 1000

#: Labels under which a FILE control is the CV itself rather than an
#: extra document. Anything else a form asks to upload - a cover
#: letter, a portfolio, a cover sheet - is additional work.
_RESUME_LABEL_MARKERS: Final[frozenset[str]] = frozenset({"resume", "cv", "curriculum vitae"})

#: Categories that are part of every form's boilerplate, so they are
#: not the employer's own questions.
_BOILERPLATE_CATEGORIES: Final[frozenset[QuestionCategory]] = frozenset(
    {
        QuestionCategory.PERSONAL,
        QuestionCategory.EEO,
        QuestionCategory.LEGAL,
        QuestionCategory.UNKNOWN,
    }
)

#: Assessments the candidate has to sit, write or record. They are
#: scored hardest because the system never attempts them: each one is
#: an hour of the candidate's life outside the automation.
_MANUAL_ASSESSMENTS: Final[frozenset[AssessmentKind]] = frozenset(
    {
        AssessmentKind.CODING_CHALLENGE,
        AssessmentKind.VIDEO_INTERVIEW,
        AssessmentKind.ASSESSMENT,
    }
)


class ComplexitySignal(StrEnum):
    """One reason the score rose, so the number is explainable."""

    MULTI_PAGE = "MULTI_PAGE"
    MANY_FIELDS = "MANY_FIELDS"
    ACCOUNT_CREATION = "ACCOUNT_CREATION"
    CUSTOM_QUESTIONS = "CUSTOM_QUESTIONS"
    LONG_FORM_QUESTIONS = "LONG_FORM_QUESTIONS"
    EXTRA_DOCUMENTS = "EXTRA_DOCUMENTS"
    ASSESSMENT = "ASSESSMENT"
    CAPTCHA = "CAPTCHA"
    MFA = "MFA"
    REFERENCES = "REFERENCES"


#: Signals whose presence means a human must take over, at least for
#: that step. Mirrors `InterruptReason`: the same conditions that
#: raise the score are the ones the execution use case pauses on.
_INTERRUPT_SIGNALS: Final[frozenset[ComplexitySignal]] = frozenset(
    {
        ComplexitySignal.CAPTCHA,
        ComplexitySignal.MFA,
        ComplexitySignal.ASSESSMENT,
        ComplexitySignal.ACCOUNT_CREATION,
    }
)


@dataclass(frozen=True, slots=True)
class ATSSignals:
    """What the adapter saw on the page that no field describes.

    These are properties of the *flow* rather than of its controls: a
    login wall in front of the form, a challenge widget, a reference
    section further down the page. They are declared by the adapter
    rather than inferred, so a signal is either observed or absent -
    never guessed.
    """

    requires_account: bool = False
    requires_mfa: bool = False
    has_captcha: bool = False
    requires_references: bool = False
    assessment: AssessmentKind = AssessmentKind.UNKNOWN
    extra_document_uploads: int = 0


@dataclass(frozen=True, slots=True)
class WeightedSignal:
    """A signal and the points it contributed."""

    signal: ComplexitySignal
    points: int
    detail: str


@dataclass(frozen=True, slots=True)
class ComplexityEstimate:
    """The 1-5 score and the signals that produced it."""

    score: int
    signals: tuple[WeightedSignal, ...] = ()

    def __post_init__(self) -> None:
        if not MIN_COMPLEXITY <= self.score <= MAX_COMPLEXITY:
            raise PermanentError(
                f"complexity must be in [{MIN_COMPLEXITY}, {MAX_COMPLEXITY}], got {self.score}",
                details={"score": self.score},
            )

    @property
    def band(self) -> ComplexityBand:
        """The preference vocabulary's three-band view of the score."""
        return band_for(self.score)

    @property
    def raised_by(self) -> tuple[ComplexitySignal, ...]:
        """The signals that rose, in the order they were detected."""
        return tuple(weight.signal for weight in self.signals)

    @property
    def requires_user_intervention(self) -> bool:
        """Whether the flow cannot be completed unattended.

        A challenge, a second factor or an assessment each need a
        human; the engine may only pause for them, never solve them.
        """
        return bool(set(self.raised_by) & _INTERRUPT_SIGNALS)

    def explain(self) -> tuple[str, ...]:
        """One human-readable line per signal, for the review screen."""
        return tuple(
            f"{weight.signal.value}: {weight.detail} (+{weight.points})" for weight in self.signals
        )


#: Score -> preference band. The middle band starts where the form
#: stops being a short one: 1-2 is a form the engine fills and the
#: candidate reads, 3 is a real questionnaire, 4-5 is a process.
_BANDS_BY_SCORE: Final[dict[int, ComplexityBand]] = {
    1: ComplexityBand.SIMPLE,
    2: ComplexityBand.SIMPLE,
    3: ComplexityBand.MODERATE,
    4: ComplexityBand.COMPLEX,
    5: ComplexityBand.COMPLEX,
}

#: Band ordering, for the ceiling comparison. The vocabulary carries
#: no rank of its own, exactly as in the discovery hard filter.
_BAND_RANK: Final[dict[ComplexityBand, int]] = {
    ComplexityBand.SIMPLE: 1,
    ComplexityBand.MODERATE: 2,
    ComplexityBand.COMPLEX: 3,
    ComplexityBand.UNKNOWN: 0,
}


def band_for(score: int) -> ComplexityBand:
    """The preference band a score falls in.

    Out-of-range scores are clamped rather than rejected: the caller
    is a UI reading a stored number, and a display path must not raise
    on a value the estimator never produces.
    """
    return _BANDS_BY_SCORE[min(MAX_COMPLEXITY, max(MIN_COMPLEXITY, score))]


def estimate_complexity(
    form: ApplicationForm,
    signals: ATSSignals | None = None,
) -> ComplexityEstimate:
    """Score one extracted form plus the signals around it.

    Deterministic and total: an empty form with no signals is the
    cheapest possible application, and a form carrying every signal
    clamps at the top of the scale.
    """
    ats = signals if signals is not None else ATSSignals()
    weights = (*_form_signals(form), *_ats_signals(ats))
    raw = MIN_COMPLEXITY + sum(weight.points for weight in weights)
    return ComplexityEstimate(score=min(MAX_COMPLEXITY, raw), signals=weights)


def is_within_ceiling(estimate: ComplexityEstimate, preferences: SearchPreferences) -> bool:
    """Whether the candidate's ceiling admits this application.

    An `UNKNOWN` ceiling admits everything: the candidate has not
    said what they want, and inventing a cap would hide applications
    they may well have wanted.
    """
    ceiling = preferences.complexity_ceiling
    if ceiling is ComplexityBand.UNKNOWN:
        return True
    return _BAND_RANK[estimate.band] <= _BAND_RANK[ceiling]


def enforce_complexity_ceiling(
    estimate: ComplexityEstimate,
    preferences: SearchPreferences,
) -> ComplexityEstimate:
    """Return the estimate when it fits the ceiling, raise when it does not.

    This is the pre-browser gate. It takes the estimate and the saved
    preferences only, so it is decidable from a posting's metadata and
    declared adapter capabilities - no session, no navigation, no
    attempt at the application itself.

    Returns the estimate so a caller can record it in one step.
    """
    if is_within_ceiling(estimate, preferences):
        return estimate
    raise PermanentError(
        "application complexity is above the candidate's ceiling; "
        "it is rejected before any browser work",
        details={
            "score": estimate.score,
            "band": estimate.band.value,
            "ceiling": preferences.complexity_ceiling.value,
            "signals": [weight.signal.value for weight in estimate.signals],
        },
    )


# ---------------------------------------------------------------------------
# Form-derived signals
# ---------------------------------------------------------------------------


def _form_signals(form: ApplicationForm) -> tuple[WeightedSignal, ...]:
    """Every signal the extracted fields alone can establish."""
    candidates = (
        _page_signal(form),
        _field_count_signal(form),
        _custom_questions_signal(form),
        _long_form_signal(form),
        _extra_documents_signal(form),
    )
    return tuple(weight for weight in candidates if weight is not None)


def _page_signal(form: ApplicationForm) -> WeightedSignal | None:
    """A form spread over several pages costs the candidate page turns."""
    pages = len({field.page_step for field in form.fields})
    points = _tier_points(pages, _PAGE_COUNT_TIERS)
    if points == 0:
        return None
    return WeightedSignal(ComplexitySignal.MULTI_PAGE, points, f"{pages} pages of fields")


def _field_count_signal(form: ApplicationForm) -> WeightedSignal | None:
    """A long form is slow to read, verify and correct."""
    points = _tier_points(len(form.fields), _FIELD_COUNT_TIERS)
    if points == 0:
        return None
    return WeightedSignal(
        ComplexitySignal.MANY_FIELDS, points, f"{len(form.fields)} fields to answer"
    )


def _custom_questions_signal(form: ApplicationForm) -> WeightedSignal | None:
    """Questions the employer's own, beyond the boilerplate every form has."""
    count = sum(_is_custom(field) for field in form.fields)
    if count == 0:
        return None
    return WeightedSignal(
        ComplexitySignal.CUSTOM_QUESTIONS, 1, f"{count} employer-specific questions"
    )


def _long_form_signal(form: ApplicationForm) -> WeightedSignal | None:
    """Controls that need a paragraph, not a value."""
    count = sum(_is_long_form(field) for field in form.fields)
    if count == 0:
        return None
    return WeightedSignal(ComplexitySignal.LONG_FORM_QUESTIONS, 1, f"{count} long-form questions")


def _extra_documents_signal(form: ApplicationForm) -> WeightedSignal | None:
    """Uploads beyond the CV: a cover letter, a portfolio, a cover sheet."""
    count = sum(_is_extra_document(field) for field in form.fields)
    if count == 0:
        return None
    return WeightedSignal(ComplexitySignal.EXTRA_DOCUMENTS, 1, f"{count} documents beyond the CV")


# ---------------------------------------------------------------------------
# Adapter-declared signals
# ---------------------------------------------------------------------------


def _ats_signals(ats: ATSSignals) -> tuple[WeightedSignal, ...]:
    """Every signal the adapter declared about the flow itself."""
    weights = (
        _flag_signal(
            ats.requires_account,
            ComplexitySignal.ACCOUNT_CREATION,
            "an account must be created",
        ),
        _flag_signal(ats.has_captcha, ComplexitySignal.CAPTCHA, "a challenge must be solved"),
        _flag_signal(ats.requires_mfa, ComplexitySignal.MFA, "a second factor is required"),
        _flag_signal(
            ats.requires_references,
            ComplexitySignal.REFERENCES,
            "references must be supplied",
        ),
        _assessment_signal(ats.assessment),
        _declared_documents_signal(ats.extra_document_uploads),
    )
    return tuple(weight for weight in weights if weight is not None)


def _flag_signal(present: bool, signal: ComplexitySignal, detail: str) -> WeightedSignal | None:
    """A boolean signal, or nothing when the flag is absent."""
    return WeightedSignal(signal, 1, detail) if present else None


def _assessment_signal(kind: AssessmentKind) -> WeightedSignal | None:
    """An assessment step, weighted hardest of the single signals."""
    if kind not in _MANUAL_ASSESSMENTS:
        return None
    return WeightedSignal(ComplexitySignal.ASSESSMENT, 2, f"a {kind.value.lower()} step")


def _declared_documents_signal(count: int) -> WeightedSignal | None:
    """Extra uploads the adapter counted outside the extracted fields."""
    if count <= 0:
        return None
    return WeightedSignal(
        ComplexitySignal.EXTRA_DOCUMENTS, 1, f"{count} further documents requested"
    )


# ---------------------------------------------------------------------------
# Field inspection
# ---------------------------------------------------------------------------


def _is_custom(field: ApplicationField) -> bool:
    """Whether the field asks something specific to this employer."""
    category = question_from_field(field).category
    return category not in _BOILERPLATE_CATEGORIES


def _is_long_form(field: ApplicationField) -> bool:
    """Whether the control expects a paragraph rather than a value."""
    if field.kind is FieldKind.TEXTAREA:
        return True
    return any(
        rule.kind is ValidationRuleKind.MAX_LENGTH
        and _max_length(rule.value) >= LONG_FORM_MIN_CHARS
        for rule in field.validation_rules
    )


def _is_extra_document(field: ApplicationField) -> bool:
    """Whether a FILE control asks for something other than the CV."""
    if field.kind is not FieldKind.FILE:
        return False
    label = DEFAULT_NORMALIZER.normalize(field.label)
    return not any(marker in label for marker in _RESUME_LABEL_MARKERS)


def _max_length(value: str) -> int:
    """A declared `maxlength`, or zero when the attribute is unusable.

    A control that declares an unparsable bound is treated as
    unbounded: refusing to classify it as long-form is the safer
    direction only if the parser is trusted, and it is not, so the
    bound is read leniently and a junk value falls back to the
    conservative reading of "not a long-form control".
    """
    try:
        return max(0, int(str(value).strip()))
    except (TypeError, ValueError):
        return 0


def _tier_points(value: int, tiers: tuple[int, ...]) -> int:
    """How many thresholds `value` is above; each is one point."""
    return sum(1 for tier in tiers if value > tier)


__all__ = [
    "LONG_FORM_MIN_CHARS",
    "MAX_COMPLEXITY",
    "MIN_COMPLEXITY",
    "ATSSignals",
    "ComplexityEstimate",
    "ComplexitySignal",
    "WeightedSignal",
    "band_for",
    "enforce_complexity_ceiling",
    "estimate_complexity",
    "is_within_ceiling",
]
