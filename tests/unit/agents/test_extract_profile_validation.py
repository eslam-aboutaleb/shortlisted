"""The extraction truthfulness gate (spec §20).

`validate_extraction` is the authoritative check between the model and the
evidence store: every fact it returns is verified against the CV text the fact
claims to have come from. A claim whose excerpt is not actually in the CV is
dropped and reported, because the rest of the system assumes the evidence store
can be trusted.

The properties pinned here are the ones a hallucinating model would break:

* an excerpt that is not in the CV is dropped, never stored with lowered
  confidence;
* an excerpt matched case-insensitively or across whitespace still counts, since
  a PDF extraction legitimately differs in spacing from the model's quote;
* an invented demographic key is refused even when the text is clean, because
  the schema having no such property is not proof the model obeyed it;
* an education record with no evidence is dropped for the same reason as a fact;
* a missing `candidate` object or a non-list `facts` is a hard error, not an
  empty profile.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.agents.extract_profile import validate_extraction
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, ResumeId

pytestmark = pytest.mark.unit

RESUME_ID = ResumeId("resume-1")

CV_TEXT = """
Eslam Aboutaleb
Backend Engineer, Cairo

Experience
Acme Corp - Backend Engineer (2020-2024)
Built a RAG platform with FastAPI and Postgres on GCP.

Education
Cairo University - BSc Computer Science (2016-2020)
"""


def _payload(
    facts: list[dict] | None = None,
    education: list[dict] | None = None,
) -> dict:
    return {
        "candidate": {"full_name": "Eslam Aboutaleb", "email": "eslam@example.test"},
        "facts": facts if facts is not None else [],
        "education": education if education is not None else [],
    }


def _fact(excerpt: str, **overrides: Any) -> dict:
    fact = {
        "category": "experience",
        "title": "Backend Engineer",
        "organization": "Acme Corp",
        "description": "Built a RAG platform with FastAPI and Postgres on GCP.",
        "evidence": [{"excerpt": excerpt, "start": 0, "end": len(excerpt)}],
    }
    fact.update(overrides)
    return fact


def _education(excerpt: str, **overrides: Any) -> dict:
    record = {
        "degree": "BSc",
        "field_of_study": "Computer Science",
        "institution": "Cairo University",
        "started_on": "2016-09-01",
        "ended_on": "2020-06-01",
        "evidence": [{"excerpt": excerpt, "start": 0, "end": len(excerpt)}],
    }
    record.update(overrides)
    return record


class TestShapeRefusals:
    def test_a_missing_candidate_object_is_a_hard_error(self) -> None:
        with pytest.raises(PermanentError, match="candidate"):
            validate_extraction({"facts": []}, cv_text=CV_TEXT, resume_id=RESUME_ID)

    def test_facts_that_are_not_a_list_is_a_hard_error(self) -> None:
        """An empty profile must never be the result of a malformed payload."""
        with pytest.raises(PermanentError, match="facts"):
            validate_extraction(
                {"candidate": {"full_name": "A"}, "facts": "nope"},
                cv_text=CV_TEXT,
                resume_id=RESUME_ID,
            )


class TestFactsAreVerifiedAgainstTheCv:
    def test_a_fact_whose_excerpt_is_in_the_cv_is_kept(self) -> None:
        report = validate_extraction(
            _payload([_fact("Built a RAG platform with FastAPI and Postgres on GCP.")]),
            cv_text=CV_TEXT,
            resume_id=RESUME_ID,
        )

        assert len(report.kept_facts) == 1
        assert report.dropped_facts == ()

    def test_a_fact_whose_excerpt_is_absent_is_dropped(self) -> None:
        """The model claiming experience the CV never mentions is the exact
        failure this gate exists to stop."""
        report = validate_extraction(
            _payload([_fact("Led the migration of a billing system to Kubernetes.")]),
            cv_text=CV_TEXT,
            resume_id=RESUME_ID,
        )

        assert report.kept_facts == ()
        assert report.dropped_facts, (
            "the unverified fact must be reported, not silently lost"
        )

    def test_the_drop_reason_names_the_evidence(self) -> None:
        report = validate_extraction(
            _payload([_fact("Led the migration of a billing system.")]),
            cv_text=CV_TEXT,
            resume_id=RESUME_ID,
        )

        assert any(
            "not found in the CV" in reason for _label, reason in report.dropped_facts
        )

    def test_a_fact_with_no_evidence_at_all_is_dropped(self) -> None:
        report = validate_extraction(
            _payload([_fact("irrelevant", evidence=[])]),
            cv_text=CV_TEXT,
            resume_id=RESUME_ID,
        )

        assert report.kept_facts == ()

    def test_a_blank_excerpt_proves_nothing_and_is_dropped(self) -> None:
        report = validate_extraction(
            _payload([_fact("   ")]),
            cv_text=CV_TEXT,
            resume_id=RESUME_ID,
        )

        assert report.kept_facts == ()

    def test_matching_tolerates_case_and_spacing_differences(self) -> None:
        """PDF extraction does not reproduce spacing exactly, so a strict
        comparison would reject every genuine quote."""
        report = validate_extraction(
            _payload(
                [_fact("built a rag platform with fastapi   and postgres on gcp.")]
            ),
            cv_text=CV_TEXT,
            resume_id=RESUME_ID,
        )

        assert len(report.kept_facts) == 1

    def test_verified_and_unverified_facts_are_separated(self) -> None:
        report = validate_extraction(
            _payload(
                [
                    _fact("Built a RAG platform with FastAPI and Postgres on GCP."),
                    _fact("Rebuilt the payments ledger in Go."),
                ]
            ),
            cv_text=CV_TEXT,
            resume_id=RESUME_ID,
        )

        assert len(report.kept_facts) == 1
        assert len(report.dropped_facts) == 1


class TestForbiddenKeys:
    def test_an_invented_demographic_key_is_dropped(self) -> None:
        """The output schema has no such property, so its presence means the
        model invented a key."""
        report = validate_extraction(
            _payload(
                [
                    _fact(
                        "Built a RAG platform with FastAPI and Postgres on GCP.",
                        gender="male",
                    )
                ]
            ),
            cv_text=CV_TEXT,
            resume_id=RESUME_ID,
        )

        assert report.kept_facts == ()
        assert any(
            "forbidden field" in reason for _label, reason in report.dropped_facts
        )

    def test_a_fact_that_is_not_an_object_is_dropped(self) -> None:
        report = validate_extraction(
            _payload(["just a string"]),
            cv_text=CV_TEXT,
            resume_id=RESUME_ID,
        )

        assert report.kept_facts == ()


class TestEducationRecords:
    def test_an_education_record_backed_by_the_cv_is_kept(self) -> None:
        report = validate_extraction(
            _payload(
                education=[
                    _education("Cairo University - BSc Computer Science (2016-2020)")
                ]
            ),
            cv_text=CV_TEXT,
            resume_id=RESUME_ID,
        )

        assert len(report.kept_education) == 1
        record = report.kept_education[0]
        assert record.institution == "Cairo University"
        assert record.degree == "BSc"
        assert record.evidence, "a kept record must carry its evidence"

    def test_an_education_record_absent_from_the_cv_is_dropped(self) -> None:
        """A degree the CV never mentions must not reach the evidence store."""
        report = validate_extraction(
            _payload(
                education=[_education("Stanford University - MSc Machine Learning")]
            ),
            cv_text=CV_TEXT,
            resume_id=RESUME_ID,
        )

        assert report.kept_education == ()
        assert report.dropped_education, "the unverified record must be reported"

    def test_an_education_record_without_evidence_is_dropped(self) -> None:
        report = validate_extraction(
            _payload(education=[_education("Cairo University", evidence=[])]),
            cv_text=CV_TEXT,
            resume_id=RESUME_ID,
        )

        assert report.kept_education == ()

    def test_an_education_item_that_is_not_an_object_is_dropped(self) -> None:
        report = validate_extraction(
            _payload(education=["Cairo University"]),
            cv_text=CV_TEXT,
            resume_id=RESUME_ID,
        )

        assert report.kept_education == ()

    def test_an_invented_demographic_key_drops_the_record(self) -> None:
        report = validate_extraction(
            _payload(
                education=[
                    _education(
                        "Cairo University - BSc Computer Science (2016-2020)",
                        religion="muslim",
                    )
                ]
            ),
            cv_text=CV_TEXT,
            resume_id=RESUME_ID,
        )

        assert report.kept_education == ()
        assert any(
            "forbidden field" in reason for _label, reason in report.dropped_education
        )

    def test_a_malformed_date_does_not_discard_the_record(self) -> None:
        """The dates are metadata; the evidence is what makes the claim true."""
        report = validate_extraction(
            _payload(
                education=[
                    _education(
                        "Cairo University - BSc Computer Science (2016-2020)",
                        started_on="not a date",
                        ended_on="also not a date",
                    )
                ]
            ),
            cv_text=CV_TEXT,
            resume_id=RESUME_ID,
        )

        assert len(report.kept_education) == 1
        assert report.kept_education[0].started_on is None

    def test_a_missing_institution_still_names_the_index(self) -> None:
        report = validate_extraction(
            _payload(education=[{"evidence": [{"excerpt": "nowhere at all"}]}]),
            cv_text=CV_TEXT,
            resume_id=RESUME_ID,
        )

        assert report.kept_education == ()
        assert report.dropped_education[0][0].startswith("education[")

    def test_education_that_is_not_a_list_is_ignored(self) -> None:
        """A malformed optional section must not fail an otherwise good run."""
        report = validate_extraction(
            {"candidate": {"full_name": "A"}, "facts": [], "education": "nope"},
            cv_text=CV_TEXT,
            resume_id=RESUME_ID,
        )

        assert report.kept_education == ()


class TestWarnings:
    def test_dropping_something_is_surfaced_as_a_warning(self) -> None:
        report = validate_extraction(
            _payload([_fact("Rebuilt the payments ledger in Go.")]),
            cv_text=CV_TEXT,
            resume_id=RESUME_ID,
        )

        assert report.warnings, "a dropped fact must be visible, not silent"

    def test_a_clean_extraction_warns_about_nothing(self) -> None:
        report = validate_extraction(
            _payload([_fact("Built a RAG platform with FastAPI and Postgres on GCP.")]),
            cv_text=CV_TEXT,
            resume_id=RESUME_ID,
        )

        assert report.warnings == ()


class TestExtractProfileAgent:
    """The orchestration around the gate: the refusals happen before and after."""

    def _agent(self, cv_text: str = CV_TEXT) -> Any:
        from app.agents.extract_profile import ExtractProfileAgent
        from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider

        llm = FakeLLMProvider()
        llm.when(purpose="extraction").returns(
            {
                "candidate": {
                    "full_name": "Eslam Aboutaleb",
                    "email": "eslam@example.test",
                },
                "facts": [
                    {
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
                ],
                "education": [],
            }
        )
        agent = ExtractProfileAgent(llm=llm, candidate_id=CandidateId("candidate-1"))
        return agent

    async def test_a_verified_extraction_produces_a_profile_and_facts(self) -> None:
        extraction, report = await self._agent().run(
            resume_id=RESUME_ID, cv_text=CV_TEXT
        )

        assert extraction.profile.full_name == "Eslam Aboutaleb"
        assert len(extraction.facts) == 1
        assert report.kept_facts, "the fact was verified against the CV"

    async def test_a_scanned_cv_is_refused_before_the_model_is_called(self) -> None:
        """OCR is deliberately not applied, so there is nothing to ground a
        profile in; spending a provider call to learn that would be waste."""
        with pytest.raises(PermanentError, match="no text layer"):
            await self._agent().run(
                resume_id=RESUME_ID, cv_text=CV_TEXT, is_scanned=True
            )

    async def test_an_empty_cv_is_refused(self) -> None:
        with pytest.raises(PermanentError, match="no text layer"):
            await self._agent().run(resume_id=RESUME_ID, cv_text="   ")

    async def test_an_unparsable_response_is_transient_not_permanent(self) -> None:
        """A provider that returned junk is worth retrying; a bad schema is not."""
        from app.agents.extract_profile import ExtractProfileAgent
        from app.domain.common.errors import TransientError
        from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider

        llm = FakeLLMProvider(default_response=None)
        agent = ExtractProfileAgent(llm=llm, candidate_id=CandidateId("candidate-1"))

        with pytest.raises(TransientError):
            await agent.run(resume_id=RESUME_ID, cv_text=CV_TEXT)

    async def test_a_response_with_no_verifiable_facts_is_refused(self) -> None:
        """An empty profile must never be stored as a candidate with no history."""
        from app.agents.extract_profile import ExtractProfileAgent
        from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider

        llm = FakeLLMProvider()
        llm.when(purpose="extraction").returns(
            {
                "candidate": {
                    "full_name": "Eslam Aboutaleb",
                    "email": "eslam@example.test",
                },
                "facts": [
                    {
                        "category": "experience",
                        "title": "Invented",
                        "evidence": [
                            {
                                "excerpt": "never appeared in the CV",
                                "start": 0,
                                "end": 4,
                            }
                        ],
                    }
                ],
                "education": [],
            }
        )
        agent = ExtractProfileAgent(llm=llm, candidate_id=CandidateId("candidate-1"))

        with pytest.raises(PermanentError, match="no verifiable facts"):
            await agent.run(resume_id=RESUME_ID, cv_text=CV_TEXT)
