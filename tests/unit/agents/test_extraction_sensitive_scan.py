"""Post-extraction sensitive-data assertion: a demographic claim is dropped.

The schema forbids demographic *keys*; this guards the
other direction - a demographic attribute hidden in the
*text* of an otherwise well-formed fact. Such a fact is
dropped, not stored: the evidence store must never hold
a claim an employer could read as demographic.
"""

from __future__ import annotations

import pytest

from app.agents.extract_profile import validate_extraction
from app.domain.common.errors import PermanentError
from app.domain.common.ids import ResumeId

pytestmark = pytest.mark.unit

RESUME_ID = ResumeId("resume-1")


def _payload(facts: list[dict]) -> dict:
    return {
        "candidate": {
            "full_name": "A. Candidate",
            "email": "a@example.com",
        },
        "facts": facts,
        "education": [],
    }


def _fact(title: str, description: str, excerpt: str) -> dict:
    return {
        "category": "experience",
        "title": title,
        "organization": "Acme",
        "description": description,
        "evidence": [{"excerpt": excerpt, "start": 0, "end": len(excerpt)}],
    }


class TestDemographicContentIsDropped:
    def test_fact_mentioning_gender_is_dropped(self) -> None:
        excerpt = "I am a female developer with 5 years of experience"
        payload = _payload([_fact("Senior Developer", excerpt, excerpt)])
        report = validate_extraction(
            payload,
            cv_text=excerpt,
            resume_id=RESUME_ID,
        )
        assert report.kept_facts == ()
        assert report.dropped_count == 1
        reason = report.dropped_facts[0][1]
        assert "demographic" in reason.lower()

    def test_fact_mentioning_age_is_dropped(self) -> None:
        excerpt = "Hired at age 30 as a backend engineer"
        payload = _payload([_fact("Backend Engineer", excerpt, excerpt)])
        report = validate_extraction(
            payload,
            cv_text=excerpt,
            resume_id=RESUME_ID,
        )
        assert report.kept_facts == ()

    def test_clean_fact_is_kept(self) -> None:
        excerpt = "Built FastAPI services on GCP for 5 years"
        payload = _payload([_fact("Backend Engineer", excerpt, excerpt)])
        report = validate_extraction(
            payload,
            cv_text=excerpt,
            resume_id=RESUME_ID,
        )
        assert len(report.kept_facts) == 1
        assert report.dropped_count == 0

    def test_demographic_in_title_is_dropped(self) -> None:
        excerpt = "Female developer"
        payload = _payload([_fact("Female Developer", "Built APIs", excerpt)])
        report = validate_extraction(
            payload,
            cv_text=excerpt,
            resume_id=RESUME_ID,
        )
        assert report.kept_facts == ()


class TestCleanExtractionUnaffected:
    def test_multiple_clean_facts_all_kept(self) -> None:
        first = "Built FastAPI services on GCP"
        second = "Designed a retrieval augmented chatbot"
        payload = _payload(
            [
                _fact("Backend Engineer", first, first),
                _fact("ML Engineer", second, second),
            ]
        )
        report = validate_extraction(
            payload,
            cv_text=f"{first}. {second}.",
            resume_id=RESUME_ID,
        )
        assert len(report.kept_facts) == 2

    def test_missing_candidate_still_raises(self) -> None:
        with pytest.raises(PermanentError):
            validate_extraction(
                {"facts": [], "education": []},
                cv_text="anything",
                resume_id=RESUME_ID,
            )
