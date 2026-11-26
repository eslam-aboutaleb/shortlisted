"""Application complexity estimation (spec §28).

The estimator is a weighted sum over what the form says and what the
adapter declared, clamped to 1-5. Each test therefore changes exactly
one input and asserts the exact score, so a change to any single
weight is visible rather than absorbed into a range.

The ceiling tests matter as much as the scoring ones: the rejection
has to be decidable from form metadata and saved preferences, before
a browser is ever opened.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.application.application.complexity import (
    MAX_COMPLEXITY,
    MIN_COMPLEXITY,
    ATSSignals,
    ComplexityEstimate,
    ComplexitySignal,
    WeightedSignal,
    band_for,
    enforce_complexity_ceiling,
    estimate_complexity,
    is_within_ceiling,
)
from app.domain.common.errors import PermanentError
from app.domain.job_search.preferences import Complexity as ComplexityBand
from app.domain.job_search.preferences import SearchPreferences
from app.domain.ports import (
    ApplicationField,
    ApplicationForm,
    FieldKind,
    ValidationRule,
    ValidationRuleKind,
)
from app.domain.ports import Complexity as AssessmentKind

pytestmark = pytest.mark.unit


def _field(
    label: str,
    kind: FieldKind = FieldKind.TEXT,
    *,
    step: int = 0,
    **extra: Any,
) -> ApplicationField:
    return ApplicationField(
        field_id=label.lower().replace(" ", "-"),
        label=label,
        kind=kind,
        required=False,
        page_step=step,
        **extra,
    )


def _form(*fields: ApplicationField) -> ApplicationForm:
    return ApplicationForm(fields=fields)


def _fields(count: int) -> tuple[ApplicationField, ...]:
    """`count` distinct plain fields, for the volume thresholds."""
    return tuple(_field(f"Question {index}") for index in range(count))


#: The cheapest possible form: three contact details the candidate
#: already has, no question the employer wrote, one page, nothing to
#: attach. Every other test starts from here and adds one thing.
BASELINE = (
    _field("First name"),
    _field("Email address", FieldKind.EMAIL),
    _field("Phone number", FieldKind.PHONE),
)


def _score(*fields: ApplicationField, signals: ATSSignals | None = None) -> int:
    return estimate_complexity(_form(*fields), signals).score


def _estimate(
    *fields: ApplicationField, signals: ATSSignals | None = None
) -> ComplexityEstimate:
    return estimate_complexity(_form(*fields), signals)


# ---------------------------------------------------------------------------
# Volume
# ---------------------------------------------------------------------------


def test_the_baseline_form_is_the_bottom_of_the_scale() -> None:
    estimate = _estimate(*BASELINE)

    assert estimate.score == MIN_COMPLEXITY
    assert estimate.band is ComplexityBand.SIMPLE
    assert estimate.signals == ()


def test_each_extra_page_raises_the_score() -> None:
    one_page = _estimate(*BASELINE).score
    two_pages = _estimate(*BASELINE, _field("Address", step=1)).score
    four_pages = _estimate(
        *BASELINE,
        _field("Address", step=1),
        _field("City", step=2),
        _field("Postal code", step=3),
        _field("Country", step=4),
    ).score

    assert one_page == 1
    assert two_pages == 2
    assert four_pages == 3


def test_each_threshold_of_fields_raises_the_score() -> None:
    # Three contact fields plus eight more is eleven, one over the
    # first threshold; twenty-three more is twenty-six, over the second.
    assert _score(*BASELINE, *_fields(7)) == 1
    assert _score(*BASELINE, *_fields(8)) == 2
    assert _score(*BASELINE, *_fields(23)) == 3


def test_an_employer_written_question_raises_the_score() -> None:
    numeric = _field("How many years of Python experience do you have?")

    estimate = _estimate(*BASELINE, numeric)

    assert estimate.raised_by == (ComplexitySignal.CUSTOM_QUESTIONS,)
    assert estimate.score == 2


def test_a_long_form_question_raises_the_score_and_a_short_one_does_not() -> None:
    short = _field("Preferred name")
    long = _field("Why do you want this role?", FieldKind.TEXTAREA)
    bounded = _field(
        "Describe yourself",
        FieldKind.TEXT,
        validation_rules=(ValidationRule(ValidationRuleKind.MAX_LENGTH, "3000"),),
    )
    unusable_bound = _field(
        "Describe yourself",
        FieldKind.TEXT,
        validation_rules=(ValidationRule(ValidationRuleKind.MAX_LENGTH, "many"),),
    )

    assert _score(*BASELINE, short) == 1
    # An open-ended question is both one the employer wrote and one
    # needing a paragraph, so both signals fire.
    assert _estimate(*BASELINE, long).raised_by == (
        ComplexitySignal.CUSTOM_QUESTIONS,
        ComplexitySignal.LONG_FORM_QUESTIONS,
    )
    assert _score(*BASELINE, long) == 3
    assert _score(*BASELINE, bounded) == 3
    # A bound the parser cannot read is not evidence of a long answer,
    # so only the custom-question signal fires.
    assert _estimate(*BASELINE, unusable_bound).raised_by == (
        ComplexitySignal.CUSTOM_QUESTIONS,
    )


def test_only_documents_beyond_the_cv_count_as_extra_work() -> None:
    cv = _field("Upload your CV", FieldKind.FILE)
    cover_letter = _field("Upload your cover letter", FieldKind.FILE)

    assert _score(*BASELINE, cv) == 1
    assert _score(*BASELINE, cv, cover_letter) == 2
    assert _score(*BASELINE, signals=ATSSignals(extra_document_uploads=2)) == 2


# ---------------------------------------------------------------------------
# Declared friction
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("signals", "signal"),
    [
        (ATSSignals(requires_account=True), ComplexitySignal.ACCOUNT_CREATION),
        (ATSSignals(has_captcha=True), ComplexitySignal.CAPTCHA),
        (ATSSignals(requires_mfa=True), ComplexitySignal.MFA),
    ],
)
def test_every_declared_interrupt_raises_the_score_and_needs_a_human(
    signals: ATSSignals,
    signal: ComplexitySignal,
) -> None:
    estimate = _estimate(*BASELINE, signals=signals)

    assert estimate.score == MIN_COMPLEXITY + 1
    assert estimate.raised_by == (signal,)
    assert estimate.requires_user_intervention


def test_references_raise_the_score_without_becoming_an_interrupt() -> None:
    """References are data the candidate supplies, not a page to solve.

    The score still rises, because chasing them is real work - but the
    engine does not have to pause for them the way it does for a
    challenge or a second factor.
    """
    estimate = _estimate(*BASELINE, signals=ATSSignals(requires_references=True))

    assert estimate.score == 2
    assert estimate.raised_by == (ComplexitySignal.REFERENCES,)
    assert not estimate.requires_user_intervention


@pytest.mark.parametrize(
    "kind",
    [
        AssessmentKind.CODING_CHALLENGE,
        AssessmentKind.VIDEO_INTERVIEW,
        AssessmentKind.ASSESSMENT,
    ],
)
def test_an_assessment_raises_the_score_twice(kind: AssessmentKind) -> None:
    estimate = _estimate(*BASELINE, signals=ATSSignals(assessment=kind))

    assert estimate.score == MIN_COMPLEXITY + 2
    assert estimate.raised_by == (ComplexitySignal.ASSESSMENT,)
    assert estimate.requires_user_intervention


def test_a_standard_flow_declares_no_assessment_and_needs_nobody() -> None:
    estimate = _estimate(
        *BASELINE, signals=ATSSignals(assessment=AssessmentKind.STANDARD)
    )

    assert estimate.score == MIN_COMPLEXITY
    assert not estimate.requires_user_intervention


def test_the_scale_clamps_at_five() -> None:
    fields = (
        *BASELINE,
        _field("Address", step=1),
        _field("City", step=2),
        _field("Postal code", step=3),
        _field("Country", step=4),
        _field("Why this role?", FieldKind.TEXTAREA),
        _field("Upload your cover letter", FieldKind.FILE),
        *_fields(30),
    )
    signals = ATSSignals(
        requires_account=True,
        requires_mfa=True,
        has_captcha=True,
        requires_references=True,
        assessment=AssessmentKind.CODING_CHALLENGE,
        extra_document_uploads=1,
    )

    estimate = _estimate(*fields, signals=signals)

    assert estimate.score == MAX_COMPLEXITY
    assert estimate.band is ComplexityBand.COMPLEX
    assert len(estimate.explain()) == len(estimate.signals)


def test_the_same_form_and_signals_always_score_the_same() -> None:
    fields = (*BASELINE, _field("Why this role?", FieldKind.TEXTAREA))
    signals = ATSSignals(requires_account=True)

    assert _estimate(*fields, signals=signals) == _estimate(*fields, signals=signals)


def test_an_out_of_range_estimate_is_rejected_at_construction() -> None:
    with pytest.raises(PermanentError, match=r"\[1, 5\]"):
        ComplexityEstimate(score=MAX_COMPLEXITY + 1)
    with pytest.raises(PermanentError, match=r"\[1, 5\]"):
        ComplexityEstimate(score=0)


def test_the_estimate_explains_itself_for_the_review_screen() -> None:
    estimate = _estimate(
        *BASELINE, signals=ATSSignals(requires_account=True, has_captcha=True)
    )

    assert estimate.explain() == (
        "ACCOUNT_CREATION: an account must be created (+1)",
        "CAPTCHA: a challenge must be solved (+1)",
    )


# ---------------------------------------------------------------------------
# The ceiling
# ---------------------------------------------------------------------------


def _preferences(ceiling: ComplexityBand) -> SearchPreferences:
    return SearchPreferences(complexity_ceiling=ceiling)


def test_an_unknown_ceiling_admits_everything() -> None:
    worst = ComplexityEstimate(score=MAX_COMPLEXITY)

    assert is_within_ceiling(worst, _preferences(ComplexityBand.UNKNOWN))
    assert (
        enforce_complexity_ceiling(worst, _preferences(ComplexityBand.UNKNOWN)) is worst
    )


def test_a_simple_ceiling_rejects_a_complex_application() -> None:
    simple = ComplexityEstimate(
        score=2,
        signals=(
            WeightedSignal(ComplexitySignal.CAPTCHA, 1, "a challenge must be solved"),
        ),
    )
    heavy = ComplexityEstimate(score=4)

    assert is_within_ceiling(simple, _preferences(ComplexityBand.SIMPLE))
    assert not is_within_ceiling(heavy, _preferences(ComplexityBand.SIMPLE))


def test_a_moderate_ceiling_admits_a_questionnaire_and_rejects_a_process() -> None:
    questionnaire = ComplexityEstimate(score=3)
    process = ComplexityEstimate(score=5)

    assert is_within_ceiling(questionnaire, _preferences(ComplexityBand.MODERATE))
    assert not is_within_ceiling(process, _preferences(ComplexityBand.MODERATE))


def test_the_ceiling_refusal_names_the_reason() -> None:
    estimate = ComplexityEstimate(
        score=5,
        signals=(
            WeightedSignal(ComplexitySignal.ASSESSMENT, 2, "a coding_challenge step"),
        ),
    )

    with pytest.raises(PermanentError) as exc:
        enforce_complexity_ceiling(estimate, _preferences(ComplexityBand.MODERATE))

    assert "before any browser work" in str(exc.value)
    assert exc.value.details["score"] == 5
    assert exc.value.details["band"] == "complex"
    assert exc.value.details["ceiling"] == "moderate"
    assert exc.value.details["signals"] == ["ASSESSMENT"]


def test_the_ceiling_is_decidable_from_metadata_alone() -> None:
    """The gate runs before any browser work.

    The estimate needs only the extracted form and the signals the
    adapter declared, which is what makes the refusal possible without
    having attempted the application.
    """
    fields = (
        *BASELINE,
        _field("Why this role?", FieldKind.TEXTAREA),
        _field("Upload your cover letter", FieldKind.FILE),
        _field("Address", step=1),
    )
    estimate = _estimate(
        *fields, signals=ATSSignals(requires_account=True, has_captcha=True)
    )

    assert estimate.score == MAX_COMPLEXITY
    with pytest.raises(PermanentError, match="above the candidate's ceiling"):
        enforce_complexity_ceiling(estimate, _preferences(ComplexityBand.SIMPLE))


def test_a_band_is_derived_from_the_score_and_clamped() -> None:
    assert band_for(1) is ComplexityBand.SIMPLE
    assert band_for(2) is ComplexityBand.SIMPLE
    assert band_for(3) is ComplexityBand.MODERATE
    assert band_for(4) is ComplexityBand.COMPLEX
    assert band_for(5) is ComplexityBand.COMPLEX
    assert band_for(99) is ComplexityBand.COMPLEX
    assert band_for(-4) is ComplexityBand.SIMPLE
