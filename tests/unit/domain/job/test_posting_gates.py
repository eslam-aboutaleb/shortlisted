from __future__ import annotations

from app.domain.job.posting_gates import (
    FAIL,
    FLAG,
    declared_languages,
    eligibility_findings,
    language_findings,
    posting_findings,
)


def test_citizenship_and_residency_requirements_fail_the_role() -> None:
    for text in (
        "You must be a US citizen to apply.",
        "Candidates must be a permanent resident of the country.",
        "UK citizenship is required for this role.",
        "Citizenship required.",
        "Open to citizens or permanent residents only.",
    ):
        found = eligibility_findings(text)
        assert [f.verdict for f in found] == [FAIL], text
        assert found[0].quote.startswith(text[:10])


def test_clearance_requirements_fail_the_role() -> None:
    for text in (
        "An active security clearance is required.",
        "Must hold TS/SCI.",
        "Candidates need a valid government clearance.",
    ):
        assert [f.verdict for f in eligibility_findings(text)] == [FAIL], text


def test_right_to_work_wording_is_flagged_for_a_person() -> None:
    found = eligibility_findings("You must have the legal right to work in the United Kingdom.")
    assert [f.verdict for f in found] == [FLAG]
    assert "United Kingdom" in found[0].quote or "united kingdom" in found[0].quote.lower()


def test_silence_and_unrelated_text_pass() -> None:
    assert eligibility_findings("") == []
    assert (
        eligibility_findings("We offer a visa sponsorship policy review. Remote worldwide.") == []
    )
    assert eligibility_findings("Experience with citizen science data is a plus.") == []


def test_a_nice_to_have_clearance_is_not_a_failure() -> None:
    assert eligibility_findings("Security clearance is a plus but not required.") == []


def test_a_required_language_the_cv_lacks_fails_and_quotes_the_sentence() -> None:
    found = language_findings("Fluent German is required.\nWe build ML tools.", {"english"})
    assert [(f.gate, f.verdict) for f in found] == [("language", FAIL)]
    assert found[0].quote == "Fluent German is required."
    assert "German" in found[0].detail


def test_a_declared_language_passes_and_an_optional_one_is_only_noted() -> None:
    assert language_findings("Fluent Arabic is required.", {"english", "arabic"}) == []
    optional = language_findings("French is a plus, fluent French speakers welcome.", {"english"})
    assert [f.verdict for f in optional] == [FLAG]


def test_a_language_named_without_a_requirement_cue_is_ignored() -> None:
    assert (
        language_findings("Our founders are based in Paris and speak French at lunch.", set()) == []
    )


def test_declared_languages_come_from_the_cv_and_always_include_english() -> None:
    assert declared_languages("Languages: Arabic (native), French (B1)") == {
        "arabic",
        "french",
        "english",
    }
    assert declared_languages("no languages listed") == {"english"}


def test_posting_findings_put_failures_before_flags() -> None:
    text = "Right to work in the UK needed. Fluent German is required."
    found = posting_findings(text, "Python engineer. Languages: Arabic")
    assert [f.verdict for f in found] == [FAIL, FLAG]
    assert found[0].reason().startswith("language fail:")
