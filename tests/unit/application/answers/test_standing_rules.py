"""Eligibility and application consents are answered from the candidate's record."""

from __future__ import annotations

import pytest

from app.application.answers.standing_rules import StandingRules
from app.domain.application_answer.classification import ApplicationQuestion, QuestionCategory
from app.domain.ports import FieldKind

EGYPT = StandingRules.from_record(location="Cairo, Egypt")


def _q(
    label: str,
    category: QuestionCategory = QuestionCategory.UNKNOWN,
    options: tuple[str, ...] = (),
    kind: FieldKind = FieldKind.CHECKBOX,
) -> ApplicationQuestion:
    return ApplicationQuestion(
        id="q", label=label, category=category, options=options, field_type=kind
    )


def _answer(
    rules: StandingRules, label: str, category: QuestionCategory, kind: FieldKind, options=()
):
    result = rules.answer_for(_q(label, category, options, kind), kind=kind, label=label)
    return result[0] if result else None


def test_residence_is_the_last_part_of_the_profile_location() -> None:
    assert EGYPT.residence_country == "Egypt"
    assert StandingRules.from_record(location="Cairo", country="Egypt").residence_country == "Egypt"
    assert StandingRules.from_record(location="").residence_country == ""


@pytest.mark.parametrize(
    "label",
    [
        "Are you legally authorized to work in the country where you currently live?",
        "Are you authorized to work for this employer?",
        "Are you legally authorized to work in Egypt?",
    ],
)
def test_authorization_follows_the_country_of_residence(label: str) -> None:
    got = _answer(EGYPT, label, QuestionCategory.WORK_AUTHORIZATION, FieldKind.RADIO, ("Yes", "No"))
    assert got == "Yes"


def test_a_question_naming_another_country_is_left_to_the_candidate() -> None:
    label = "Are you legally authorized to work in the United States?"
    assert _answer(EGYPT, label, QuestionCategory.WORK_AUTHORIZATION, FieldKind.RADIO) is None
    spons = "Will you require sponsorship to work in Germany?"
    assert _answer(EGYPT, spons, QuestionCategory.SPONSORSHIP, FieldKind.RADIO) is None


def test_sponsorship_is_no_where_the_candidate_lives() -> None:
    label = "Will you now or in the future require employer sponsorship for a work visa?"
    assert (
        _answer(EGYPT, label, QuestionCategory.SPONSORSHIP, FieldKind.RADIO, ("Yes", "No")) == "No"
    )


def test_without_a_known_residence_nothing_is_decided() -> None:
    nowhere = StandingRules.from_record(location="")
    label = "Are you authorized to work here?"
    assert _answer(nowhere, label, QuestionCategory.WORK_AUTHORIZATION, FieldKind.RADIO) is None


def test_an_option_the_form_does_not_offer_is_not_invented() -> None:
    label = "Do you require sponsorship?"
    got = _answer(EGYPT, label, QuestionCategory.SPONSORSHIP, FieldKind.SELECT, ("Maybe", "Later"))
    assert got is None


@pytest.mark.parametrize(
    "label",
    [
        "I agree",
        "I consent to the processing and transfer of my personal data",
        "I have read the Privacy Notice",
        "I agree to the confidentiality terms of this application",
        "Confirm",
    ],
)
def test_application_consents_are_accepted(label: str) -> None:
    got = _answer(EGYPT, label, QuestionCategory.UNKNOWN, FieldKind.CHECKBOX)
    assert got == ("Yes" if label != "Confirm" else None)


@pytest.mark.parametrize(
    "label",
    [
        "I agree to binding arbitration of all disputes",
        "I agree to a non-compete for 24 months",
        "I consent to a background check",
        "I agree to pay the application fee",
        "I agree to share my passport and national ID",
        "I agree to record a video interview",
        "I agree to receive marketing emails",
    ],
)
def test_contracts_payments_ids_and_marketing_are_never_decided(label: str) -> None:
    assert _answer(EGYPT, label, QuestionCategory.UNKNOWN, FieldKind.CHECKBOX) is None


def test_a_yes_no_consent_picks_the_affirmative_option() -> None:
    label = "Do you consent to the processing of your data for this application?"
    got = _answer(EGYPT, label, QuestionCategory.UNKNOWN, FieldKind.RADIO, ("Yes", "No"))
    assert got == "Yes"
    assert (
        _answer(EGYPT, label, QuestionCategory.UNKNOWN, FieldKind.SELECT, ("Red", "Blue")) is None
    )


def test_the_candidate_can_switch_consents_off() -> None:
    off = StandingRules.from_record(location="Cairo, Egypt", auto_consent_value="No")
    assert off.auto_consent is False
    assert _answer(off, "I agree", QuestionCategory.UNKNOWN, FieldKind.CHECKBOX) is None
    auth = "Are you authorized to work where you live?"
    assert _answer(off, auth, QuestionCategory.WORK_AUTHORIZATION, FieldKind.RADIO) == "Yes"
