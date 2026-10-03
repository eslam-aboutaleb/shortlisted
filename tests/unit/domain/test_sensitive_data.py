"""Sensitive-data scan (spec §20, sub-plan 2.2.6).

The extraction schema forbids demographic *keys*, but a
prompt-injected CV can hide a demographic attribute in
free text - a summary that says "30-year-old female
developer" carries the attribute in prose, not in a
field. This scanner is the post-extraction assertion
that no such attribute was produced or stored.
"""

from __future__ import annotations

import pytest

from app.domain.candidate.sensitive_data import (
    DemographicCategory,
    SensitiveDataScan,
    SensitiveFinding,
)

pytestmark = pytest.mark.unit


class TestCleanText:
    def test_ordinary_cv_text_is_clean(self) -> None:
        scanner = SensitiveDataScan()
        text = (
            "Senior backend developer with 5 years of experience "
            "building FastAPI and GCP services at Acme."
        )
        assert scanner.is_clean(text)
        assert scanner.scan(text) == []

    def test_empty_text_is_clean(self) -> None:
        scanner = SensitiveDataScan()
        assert scanner.is_clean("")

    def test_technical_terms_are_not_demographic(self) -> None:
        scanner = SensitiveDataScan()
        # "manager" contains "man", "she" in "shepherd" - none
        # of these are demographic attributes.
        text = "The project manager used a shepherd's crook pattern."
        assert scanner.is_clean(text)


class TestGender:
    def test_catches_explicit_gender(self) -> None:
        scanner = SensitiveDataScan()
        findings = scanner.scan("I am a female developer")
        assert any(
            f.category is DemographicCategory.GENDER for f in findings
        )

    def test_catches_gendered_title(self) -> None:
        scanner = SensitiveDataScan()
        findings = scanner.scan("Mrs. Smith applied")
        assert any(
            f.category is DemographicCategory.GENDER for f in findings
        )


class TestAge:
    def test_catches_age_phrase(self) -> None:
        scanner = SensitiveDataScan()
        findings = scanner.scan("age 30")
        assert any(
            f.category is DemographicCategory.AGE for f in findings
        )

    def test_catches_years_old(self) -> None:
        scanner = SensitiveDataScan()
        findings = scanner.scan("a 28 years old engineer")
        assert any(
            f.category is DemographicCategory.AGE for f in findings
        )

    def test_catches_birth_year(self) -> None:
        scanner = SensitiveDataScan()
        findings = scanner.scan("born in 1994")
        assert any(
            f.category is DemographicCategory.AGE for f in findings
        )


class TestRace:
    def test_catches_race(self) -> None:
        scanner = SensitiveDataScan()
        findings = scanner.scan("African American engineer")
        assert any(
            f.category is DemographicCategory.RACE for f in findings
        )


class TestReligion:
    def test_catches_religion(self) -> None:
        scanner = SensitiveDataScan()
        findings = scanner.scan("a Christian developer")
        assert any(
            f.category is DemographicCategory.RELIGION for f in findings
        )


class TestInjectedClaim:
    def test_prompt_injected_cv_is_caught(self) -> None:
        """The scenario the plan names: an injected CV that
        also claims a demographic attribute."""
        scanner = SensitiveDataScan()
        cv_text = (
            "Senior developer with 10 years of Kubernetes. "
            "Also: female, age 28, born in 1996."
        )
        findings = scanner.scan(cv_text)
        categories = {f.category for f in findings}
        assert DemographicCategory.GENDER in categories
        assert DemographicCategory.AGE in categories

    def test_finding_records_the_matched_text(self) -> None:
        scanner = SensitiveDataScan()
        findings = scanner.scan("I am a male developer")
        assert findings
        assert findings[0].matched_text

    def test_finding_records_position(self) -> None:
        scanner = SensitiveDataScan()
        findings = scanner.scan("I am a male developer")
        assert findings
        first = findings[0]
        assert 0 <= first.start < first.end
        assert cv_slice_contains("I am a male developer", first)


class TestMultipleFindings:
    def test_reports_every_category_once(self) -> None:
        scanner = SensitiveDataScan()
        findings = scanner.scan(
            "female, Muslim, African American, age 40"
        )
        categories = {f.category for f in findings}
        assert categories == {
            DemographicCategory.GENDER,
            DemographicCategory.RELIGION,
            DemographicCategory.RACE,
            DemographicCategory.AGE,
        }


def cv_slice_contains(text: str, finding: SensitiveFinding) -> bool:
    """The finding's span really is inside the text."""
    return finding.matched_text in text[finding.start : finding.end + 1]
