"""Strict extraction schemas.

Sub-plan 2.2.1: the extraction agent's output is validated
against strict Pydantic schemas. `extra='forbid'` means a
model that invents a demographic field (race, gender, age)
is rejected rather than stored. There is deliberately no
field to put one in.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.agents.extractor.schemas import (
    Achievement,
    Certification,
    Education,
    EvidenceItem,
    ExtractionPayload,
    Fact,
    LanguageSkill,
    PersonalInfo,
    Project,
    WorkExperience,
)

pytestmark = pytest.mark.unit


class TestPersonalInfo:
    def test_minimal(self) -> None:
        info = PersonalInfo(full_name="A. Candidate", email="a@example.com")
        assert info.full_name == "A. Candidate"

    def test_requires_name_and_email(self) -> None:
        with pytest.raises(ValidationError):
            PersonalInfo(full_name="A. Candidate")
        with pytest.raises(ValidationError):
            PersonalInfo(email="a@example.com")

    def test_rejects_demographic_fields(self) -> None:
        for field in (
            "race", "ethnicity", "gender", "age", "date_of_birth",
            "religion", "disability", "veteran_status",
            "marital_status", "sexual_orientation", "nationality",
        ):
            with pytest.raises(ValidationError) as exc:
                PersonalInfo(
                    full_name="A. Candidate",
                    email="a@example.com",
                    **{field: "value"},
                )
            assert "Extra inputs are not permitted" in str(exc.value)

    def test_rejects_extra_fields(self) -> None:
        with pytest.raises(ValidationError):
            PersonalInfo(
                full_name="A. Candidate",
                email="a@example.com",
                invented_field="x",
            )


class TestWorkExperience:
    def test_minimal(self) -> None:
        job = WorkExperience(title="Engineer", organization="Acme")
        assert job.title == "Engineer"
        assert job.organization == "Acme"

    def test_rejects_demographic_fields(self) -> None:
        with pytest.raises(ValidationError):
            WorkExperience(
                title="Engineer",
                organization="Acme",
                race="value",
            )

    def test_dates_are_optional_strings(self) -> None:
        job = WorkExperience(
            title="Engineer",
            organization="Acme",
            started_on="2020-01-01",
            ended_on="2021-01-01",
            is_current=False,
        )
        assert job.started_on == "2020-01-01"


class TestOtherSchemas:
    def test_project(self) -> None:
        project = Project(name="RAG chatbot", description="A chatbot")
        assert project.name == "RAG chatbot"
        with pytest.raises(ValidationError):
            Project(name="RAG chatbot", gender="x")

    def test_education(self) -> None:
        edu = Education(degree="BSc", institution="University")
        assert edu.degree == "BSc"
        with pytest.raises(ValidationError):
            Education(degree="BSc", age=30)

    def test_certification(self) -> None:
        cert = Certification(name="AWS SA", issuer="AWS")
        assert cert.name == "AWS SA"
        with pytest.raises(ValidationError):
            Certification(name="AWS SA", religion="x")

    def test_language_skill(self) -> None:
        lang = LanguageSkill(language="Arabic", proficiency="native")
        assert lang.language == "Arabic"
        with pytest.raises(ValidationError):
            LanguageSkill(language="Arabic", ethnicity="x")

    def test_achievement(self) -> None:
        ach = Achievement(description="Shipped a feature")
        assert ach.description == "Shipped a feature"
        with pytest.raises(ValidationError):
            Achievement(description="x", marital_status="x")


class TestExtractionPayload:
    def test_minimal_payload(self) -> None:
        payload = ExtractionPayload(
            candidate=PersonalInfo(
                full_name="A. Candidate", email="a@example.com"
            ),
            facts=[],
        )
        assert payload.candidate.full_name == "A. Candidate"

    def test_rejects_demographic_field_anywhere(self) -> None:
        """A demographic key anywhere in the payload is rejected."""
        with pytest.raises(ValidationError):
            ExtractionPayload.model_validate(
                {
                    "candidate": {
                        "full_name": "A. Candidate",
                        "email": "a@example.com",
                        "gender": "female",
                    },
                    "facts": [],
                }
            )

    def test_fact_with_demographic_field_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ExtractionPayload.model_validate(
                {
                    "candidate": {
                        "full_name": "A. Candidate",
                        "email": "a@example.com",
                    },
                    "facts": [
                        {
                            "title": "Engineer",
                            "organization": "Acme",
                            "category": "experience",
                            "age": 42,
                        }
                    ],
                }
            )

    def test_round_trips_through_json(self) -> None:
        payload = ExtractionPayload(
            candidate=PersonalInfo(
                full_name="A. Candidate", email="a@example.com"
            ),
            facts=[
                Fact(
                    category="experience",
                    title="Engineer",
                    organization="Acme",
                    evidence=[
                        EvidenceItem(
                            excerpt="Engineer at Acme", start=0, end=17
                        )
                    ],
                )
            ],
        )
        restored = ExtractionPayload.model_validate_json(
            payload.model_dump_json()
        )
        assert restored.facts[0].title == "Engineer"
