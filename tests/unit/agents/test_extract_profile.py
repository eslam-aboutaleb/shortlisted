"""The profile block is verified against the CV (spec §16, §20, §21).

The extraction prompt promises the candidate block is *copied* from the CV,
never composed: "Copy what is written. Never infer, assume, complete, or
reasonably guess." So the block is checked with the same normalised-substring
primitive the facts use - NFKC, invisible characters stripped, then a
substring test - and a field the CV does not contain is a field the model
invented.

The properties pinned here are the ones a hallucinating model would break:

* a profile field that occurs in the CV is verified and kept;
* a profile field that does not occur is dropped and reported, never stored
  at full confidence for an employer to read;
* a link the CV does not contain is dropped, while the verified ones stay;
* `full_name` and `email` are required by `CandidateProfile`, so an
  unverified one cannot be dropped - it is surfaced in the report instead,
  which is the honest limit of what the domain object allows.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.agents.extract_profile import ExtractProfileAgent, validate_extraction
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, ResumeId

pytestmark = pytest.mark.unit

RESUME_ID = ResumeId("resume-1")

CV_TEXT = """Eslam Aboutaleb
Senior Backend Engineer
Cairo, Egypt
eslam@example.com

EXPERIENCE
Acme Corp - Backend Engineer (2020-2024)
Built a RAG platform with FastAPI and Postgres on GCP.

EDUCATION
Cairo University - BSc Computer Science (2016-2020)
"""

#: A verified fact, so an agent run has something the CV backs.
_VERIFIED_FACT: dict[str, Any] = {
    "category": "experience",
    "title": "Backend Engineer",
    "organization": "Acme Corp",
    "description": "Built a RAG platform with FastAPI and Postgres on GCP.",
    "evidence": [
        {
            "excerpt": "Built a RAG platform with FastAPI and Postgres on GCP.",
            "start": 0,
            "end": 51,
        }
    ],
}


def _payload(candidate: dict[str, Any]) -> dict[str, Any]:
    return {"candidate": candidate, "facts": [_VERIFIED_FACT], "education": []}


def _candidate(**overrides: Any) -> dict[str, Any]:
    """A candidate block: name, email, headline, city and country are in the
    CV; the phone, summary and link are not."""
    block: dict[str, Any] = {
        "full_name": "Eslam Aboutaleb",
        "email": "eslam@example.com",
        "phone": "+201000000000",
        "location_city": "Cairo",
        "location_country": "Egypt",
        "headline": "Senior Backend Engineer",
        "summary": "Invented a decade of platform engineering at scale.",
        "links": ["https://linkedin.com/in/eslam-aboutaleb"],
    }
    block.update(overrides)
    return block


class TestProfileFieldsAreVerified:
    def test_a_profile_field_the_cv_contains_is_verified_and_kept(self) -> None:
        report = validate_extraction(
            _payload(_candidate()), cv_text=CV_TEXT, resume_id=RESUME_ID
        )

        assert set(report.verified_profile_fields) >= {
            "full_name",
            "email",
            "headline",
            "location_city",
            "location_country",
        }
        assert "headline" not in report.unverified_profile_fields

    def test_a_headline_the_cv_does_not_contain_is_dropped_not_trusted(self) -> None:
        """The headline is filled into an ATS as the candidate's own title, so a
        model-composed one is an unverified claim about them."""
        report = validate_extraction(
            _payload(
                _candidate(headline="Principal Architect of Distributed Platforms")
            ),
            cv_text=CV_TEXT,
            resume_id=RESUME_ID,
        )

        assert "headline" in report.unverified_profile_fields
        assert "headline" not in report.verified_profile_fields

    def test_phone_summary_and_links_absent_from_the_cv_are_reported(self) -> None:
        report = validate_extraction(
            _payload(_candidate()), cv_text=CV_TEXT, resume_id=RESUME_ID
        )

        assert set(report.unverified_profile_fields) >= {"phone", "summary", "links"}

    def test_the_drop_is_surfaced_as_a_warning(self) -> None:
        report = validate_extraction(
            _payload(_candidate()), cv_text=CV_TEXT, resume_id=RESUME_ID
        )

        assert any("absent from the CV" in warning for warning in report.warnings)

    def test_matching_tolerates_case_and_spacing_differences(self) -> None:
        report = validate_extraction(
            _payload(
                _candidate(
                    full_name="eslam   aboutaleb", headline="senior backend engineer"
                )
            ),
            cv_text=CV_TEXT,
            resume_id=RESUME_ID,
        )

        assert set(report.verified_profile_fields) >= {"full_name", "headline"}

    def test_a_clean_profile_block_warns_about_nothing(self) -> None:
        report = validate_extraction(
            _payload(_candidate(phone=None, summary=None, links=[])),
            cv_text=CV_TEXT,
            resume_id=RESUME_ID,
        )

        assert report.unverified_profile_fields == ()
        assert report.warnings == ()

    def test_the_report_records_both_lists_in_as_dict(self) -> None:
        report = validate_extraction(
            _payload(_candidate()), cv_text=CV_TEXT, resume_id=RESUME_ID
        )

        as_dict = report.as_dict()
        assert "headline" in as_dict["verified_profile_fields"]
        assert "summary" in as_dict["unverified_profile_fields"]


class TestUnverifiedIdentityFieldsAreSurfaced:
    def test_an_unverified_email_is_recorded_and_kept(self) -> None:
        """`CandidateProfile` requires a name and an email, so an unverified one
        cannot be dropped the way a headline can. The report says so instead:
        the limit is the domain object's, not a silent trust."""
        report = validate_extraction(
            _payload(_candidate(email="nobody@elsewhere.test")),
            cv_text=CV_TEXT,
            resume_id=RESUME_ID,
        )

        assert "email" in report.unverified_profile_fields
        assert "email" not in report.verified_profile_fields

    def test_an_unverified_name_is_recorded_and_kept(self) -> None:
        report = validate_extraction(
            _payload(_candidate(full_name="Someone Else Entirely")),
            cv_text=CV_TEXT,
            resume_id=RESUME_ID,
        )

        assert "full_name" in report.unverified_profile_fields


class TestExtractProfileAgentProfileBlock:
    """The agent's orchestration: the block is verified, and the unverified
    parts never reach the stored profile."""

    def _agent(self, candidate: dict[str, Any] | None = None) -> Any:
        from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider

        llm = FakeLLMProvider()
        llm.when(purpose="extraction").returns(
            _payload(candidate if candidate is not None else _candidate())
        )
        return ExtractProfileAgent(llm=llm, candidate_id=CandidateId("candidate-1"))

    async def test_a_verified_extraction_keeps_the_verified_profile_fields(
        self,
    ) -> None:
        extraction, report = await self._agent().run(
            resume_id=RESUME_ID, cv_text=CV_TEXT
        )

        assert extraction.profile.full_name == "Eslam Aboutaleb"
        assert extraction.profile.email == "eslam@example.com"
        assert extraction.profile.headline == "Senior Backend Engineer"
        assert extraction.profile.location_city == "Cairo"
        assert extraction.profile.location_country == "Egypt"
        assert "headline" in report.verified_profile_fields

    async def test_a_hallucinated_headline_phone_and_link_never_reach_the_profile(
        self,
    ) -> None:
        extraction, report = await self._agent(
            _candidate(headline="Principal Architect of Distributed Platforms")
        ).run(resume_id=RESUME_ID, cv_text=CV_TEXT)

        # Dropped, not stored at a lowered confidence: there is nowhere in the
        # profile for an unverified claim to hide.
        assert extraction.profile.headline is None
        assert extraction.profile.phone is None
        assert extraction.profile.summary is None
        assert extraction.profile.links == ()
        assert set(report.unverified_profile_fields) >= {
            "headline",
            "phone",
            "summary",
            "links",
        }
        assert any("absent from the CV" in warning for warning in extraction.warnings)

    async def test_a_scanned_cv_is_still_refused_before_the_model_is_called(
        self,
    ) -> None:
        with pytest.raises(PermanentError, match="no text layer"):
            await self._agent().run(
                resume_id=RESUME_ID, cv_text=CV_TEXT, is_scanned=True
            )
