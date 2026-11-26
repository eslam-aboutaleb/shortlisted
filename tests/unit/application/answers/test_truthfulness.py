"""Claim-level truthfulness validation (spec §16, §21, §63).

The truthfulness validator is a security boundary
(eng. spec §38): every claim of a generated answer
must map to evidence in the career knowledge base.
Claim extraction is done by the model (it is good at
splitting sentences), but the mapping of each claim
to evidence is deterministic - token overlap plus
exact numeric matching - because a security gate must
be reproducible. An answer with an unsupported claim
is BLOCKed, never trimmed.
"""

from __future__ import annotations

import pytest

from app.application.answers.validate import (
    Claim,
    TruthfulnessValidator,
    Verdict,
)
from app.domain.application_answer.answer import GeneratedAnswer
from app.domain.application_answer.classification import (
    QuestionCategory,
)
from app.domain.candidate.career import (
    CareerFact,
    CareerKnowledgeBase,
    EvidenceKind,
    EvidenceSpan,
    FactCategory,
)
from app.domain.common.errors import TransientError
from app.domain.common.ids import CandidateId, FactId
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider

pytestmark = pytest.mark.unit

_CANDIDATE = CandidateId("test-candidate")


def _span(excerpt: str) -> EvidenceSpan:
    return EvidenceSpan(
        source_id="resume-1",
        source_kind=EvidenceKind.CV_TEXT,
        start=0,
        end=len(excerpt),
        excerpt=excerpt,
    )


def _fact(
    fact_id: str,
    title: str,
    description: str,
    *,
    category: FactCategory = FactCategory.EXPERIENCE,
    organization: str | None = None,
    months: int | None = None,
) -> CareerFact:
    return CareerFact(
        id=FactId(fact_id),
        candidate_id=_CANDIDATE,
        category=category,
        title=title,
        organization=organization,
        description=description,
        months_duration=months,
        evidence=(_span(f"{title} {description}"),),
    )


def _knowledge(*facts: CareerFact) -> CareerKnowledgeBase:
    return CareerKnowledgeBase(candidate_id=_CANDIDATE, facts=facts)


def _answer(text: str) -> GeneratedAnswer:
    return GeneratedAnswer(
        question_id="q1",
        question="Describe your experience?",
        category=QuestionCategory.OPEN_ENDED,
        answer=text,
        grounded=True,
        evidence_ids=("fact-1",),
    )


class TestClaimExtraction:
    async def test_the_answer_is_split_into_claims(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        fake_llm.when(purpose="validation").returns(
            {"claims": ["built a RAG platform", "used FastAPI", "used GCP"]}
        )
        validator = TruthfulnessValidator(
            fake_llm,
            _knowledge(
                _fact(
                    "fact-1",
                    "Backend Engineer",
                    "Built a RAG platform with FastAPI and GCP",
                    organization="Acme",
                ),
            ),
        )
        report = await validator.validate(
            _answer("I built a RAG platform with FastAPI and GCP.")
        )
        assert [claim.text for claim in report.claims] == [
            "built a RAG platform",
            "used FastAPI",
            "used GCP",
        ]
        calls = fake_llm.calls_for("validation")
        assert len(calls) == 1
        assert calls[0].prompt_version == "validation@v1"

    async def test_an_unparsable_extraction_is_a_transient_error(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        fake_llm.when(purpose="validation").returns("not json")
        validator = TruthfulnessValidator(fake_llm, _knowledge())
        with pytest.raises(TransientError):
            await validator.validate(_answer("I built a RAG platform."))

    async def test_a_blank_answer_passes_vacuously(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        validator = TruthfulnessValidator(fake_llm, _knowledge())
        report = await validator.validate(
            GeneratedAnswer(
                question_id="q1",
                question="Q",
                category=QuestionCategory.SALARY,
                answer="",
                grounded=False,
                needs_user_review=True,
            )
        )
        assert report.verdict is Verdict.PASS
        assert fake_llm.call_count == 0


class TestEvidenceMapping:
    async def test_supported_claims_map_to_evidence(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        fake_llm.when(purpose="validation").returns(
            {"claims": ["built a RAG platform", "used FastAPI", "used GCP"]}
        )
        validator = TruthfulnessValidator(
            fake_llm,
            _knowledge(
                _fact(
                    "fact-1",
                    "Backend Engineer",
                    "Built a RAG platform with FastAPI and GCP",
                    organization="Acme",
                ),
            ),
        )
        report = await validator.validate(
            _answer("I built a RAG platform with FastAPI and GCP.")
        )
        assert report.verdict is Verdict.PASS
        assert report.valid is True
        assert report.grounded is True
        assert report.unsupported_claims == ()
        assert report.evidence == ("fact-1",)
        assert all(claim.evidence_ids == ("fact-1",) for claim in report.claims)

    async def test_an_unsupported_claim_is_rejected(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        fake_llm.when(purpose="validation").returns(
            {"claims": ["I have Kubernetes experience"]}
        )
        validator = TruthfulnessValidator(
            fake_llm,
            _knowledge(
                _fact(
                    "fact-1",
                    "Backend Engineer",
                    "Built a RAG platform with FastAPI and GCP",
                    organization="Acme",
                ),
            ),
        )
        report = await validator.validate(_answer("I have Kubernetes experience."))
        assert report.verdict is Verdict.BLOCK
        assert report.valid is False
        assert report.grounded is False
        assert len(report.unsupported_claims) == 1
        assert "kubernetes" in report.unsupported_claims[0].lower()
        assert report.evidence == ()

    async def test_a_rephrased_supported_fact_passes(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        fake_llm.when(purpose="validation").returns(
            {"claims": ["I built a RAG platform using FastAPI and GCP"]}
        )
        validator = TruthfulnessValidator(
            fake_llm,
            _knowledge(
                _fact(
                    "fact-1",
                    "Backend Engineer",
                    "Built a RAG platform with FastAPI and GCP",
                    organization="Acme",
                ),
            ),
        )
        report = await validator.validate(
            _answer("I built a RAG platform using FastAPI and GCP.")
        )
        assert report.verdict is Verdict.PASS
        assert report.evidence == ("fact-1",)

    async def test_numeric_claims_must_match_the_facts_exactly(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        fake_llm.when(purpose="validation").returns(
            {"claims": ["I have 5 years of FastAPI experience"]}
        )
        validator = TruthfulnessValidator(
            fake_llm,
            _knowledge(
                _fact(
                    "fact-1",
                    "Backend Engineer",
                    "3 years building FastAPI services",
                    organization="Acme",
                    months=36,
                ),
            ),
        )
        report = await validator.validate(
            _answer("I have 5 years of FastAPI experience.")
        )
        assert report.verdict is Verdict.BLOCK
        assert "I have 5 years of FastAPI experience" in report.unsupported_claims

    async def test_matching_numeric_claims_pass(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        fake_llm.when(purpose="validation").returns(
            {"claims": ["I have 3 years of FastAPI experience"]}
        )
        validator = TruthfulnessValidator(
            fake_llm,
            _knowledge(
                _fact(
                    "fact-1",
                    "Backend Engineer",
                    "3 years building FastAPI services",
                    organization="Acme",
                    months=36,
                ),
            ),
        )
        report = await validator.validate(
            _answer("I have 3 years of FastAPI experience.")
        )
        assert report.verdict is Verdict.PASS
        assert report.evidence == ("fact-1",)

    async def test_a_claim_split_across_facts_maps_to_all_of_them(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        fake_llm.when(purpose="validation").returns(
            {"claims": ["built a RAG platform", "administered Kubernetes"]}
        )
        validator = TruthfulnessValidator(
            fake_llm,
            _knowledge(
                _fact(
                    "fact-1",
                    "Backend Engineer",
                    "Built a RAG platform with FastAPI and GCP",
                    organization="Acme",
                ),
                _fact(
                    "fact-2",
                    "Platform Engineer",
                    "Administered Kubernetes clusters",
                    organization="Acme",
                ),
            ),
        )
        report = await validator.validate(
            _answer("I built a RAG platform and administered Kubernetes.")
        )
        assert report.verdict is Verdict.PASS
        assert set(report.evidence) == {"fact-1", "fact-2"}
        by_text = {claim.text: claim for claim in report.claims}
        assert by_text["built a RAG platform"].evidence_ids == ("fact-1",)
        assert by_text["administered Kubernetes"].evidence_ids == ("fact-2",)


class TestReportShape:
    def test_the_report_exposes_its_verdict(self) -> None:
        report = Verdict.PASS
        assert report.value == "pass"
        blocked = Verdict.BLOCK
        assert blocked.value == "block"

    def test_claims_carry_their_evidence(self) -> None:
        claim = Claim(text="used FastAPI", evidence_ids=("fact-1",))
        assert claim.text == "used FastAPI"
        assert claim.evidence_ids == ("fact-1",)


def test_unreviewed_facts_are_excluded_from_application_evidence():
    from dataclasses import replace

    fact = replace(
        _fact("review-fact", "Python", "I build Python services."),
        allowed_for_application=False,
    )
    knowledge = CareerKnowledgeBase(candidate_id=_CANDIDATE, facts=(fact,))
    assert knowledge.facts == ()
    assert knowledge.answerable(fact.title) == ()
    assert knowledge.citations_for(fact.title) == ()
    reviewed = replace(fact, allowed_for_application=True)
    assert CareerKnowledgeBase(candidate_id=_CANDIDATE, facts=(reviewed,)).facts == (
        reviewed,
    )
