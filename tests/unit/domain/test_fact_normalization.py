"""Fact normalisation.

Sub-plan 2.3.2: the evidence store must not contain
near-duplicates, compound facts, or claims that cannot
be traced to the source. This module normalises a raw
extraction into a clean fact list.
"""

from __future__ import annotations

import pytest

from app.domain.candidate.career import (
    CareerFact,
    EvidenceKind,
    EvidenceSpan,
    FactCategory,
    FactOrigin,
)
from app.domain.candidate.normalization import (
    FactNormalizer,
    split_compound_fact,
)
from app.domain.common.ids import CandidateId, FactId, ResumeId

pytestmark = pytest.mark.unit

RESUME_ID = ResumeId("resume-1")
CANDIDATE_ID = CandidateId("cand-1")


def _span(excerpt: str, start: int = 0) -> EvidenceSpan:
    return EvidenceSpan(
        source_id=str(RESUME_ID),
        source_kind=EvidenceKind.CV_TEXT,
        start=start,
        end=start + len(excerpt),
        excerpt=excerpt,
    )


def _fact(
    title: str,
    *,
    category: FactCategory = FactCategory.SKILL,
    evidence: tuple[EvidenceSpan, ...] | None = None,
    allowed: bool = True,
) -> CareerFact:
    return CareerFact(
        id=FactId(f"fact-{title}"),
        candidate_id=CANDIDATE_ID,
        category=category,
        title=title,
        evidence=evidence or (_span(title),),
        allowed_for_application=allowed,
    )


class TestDedupeNearIdentical:
    def test_exact_duplicates_collapse(self) -> None:
        normalizer = FactNormalizer()
        facts = [_fact("Python"), _fact("Python")]
        result = normalizer.dedupe(facts)
        assert len(result) == 1

    def test_case_and_whitespace_variants_collapse(self) -> None:
        normalizer = FactNormalizer()
        facts = [_fact("Python"), _fact("  python ")]
        result = normalizer.dedupe(facts)
        assert len(result) == 1

    def test_distinct_facts_are_kept(self) -> None:
        normalizer = FactNormalizer()
        facts = [_fact("Python"), _fact("FastAPI")]
        result = normalizer.dedupe(facts)
        assert len(result) == 2

    def test_dedup_keeps_the_richer_evidence(self) -> None:
        normalizer = FactNormalizer()
        sparse = _fact("Python", evidence=(_span("Python"),))
        rich = _fact(
            "Python",
            evidence=(_span("Python"), _span("python", start=10)),
        )
        result = normalizer.dedupe([sparse, rich])
        assert len(result) == 1
        assert len(result[0].evidence) == 2

    def test_different_categories_are_not_duplicates(self) -> None:
        normalizer = FactNormalizer()
        facts = [
            _fact("Python", category=FactCategory.SKILL),
            _fact("Python", category=FactCategory.PROJECT),
        ]
        result = normalizer.dedupe(facts)
        assert len(result) == 2


class TestSplitCompoundFact:
    def test_and_separated_skills_split(self) -> None:
        compound = _fact("Python and FastAPI and GCP")
        parts = split_compound_fact(compound)
        assert [p.title for p in parts] == ["Python", "FastAPI", "GCP"]

    def test_comma_separated_skills_split(self) -> None:
        compound = _fact("Python, FastAPI, GCP")
        parts = split_compound_fact(compound)
        assert len(parts) == 3

    def test_single_skill_is_not_split(self) -> None:
        single = _fact("Python")
        parts = split_compound_fact(single)
        assert len(parts) == 1
        assert parts[0].title == "Python"

    def test_split_preserves_evidence(self) -> None:
        compound = _fact("Python and FastAPI")
        parts = split_compound_fact(compound)
        for part in parts:
            assert part.evidence, "a split part keeps its evidence"

    def test_split_preserves_category_and_origin(self) -> None:
        compound = _fact(
            "Python and FastAPI",
            category=FactCategory.SKILL,
        )
        parts = split_compound_fact(compound)
        for part in parts:
            assert part.category is FactCategory.SKILL
            assert part.origin is FactOrigin.CV


class TestVerifiability:
    def test_unverifiable_fact_is_marked_not_allowed(self) -> None:
        normalizer = FactNormalizer()
        # A fact whose evidence does not contain its own title
        # cannot be quoted in an application.
        fact = CareerFact(
            id=FactId("f1"),
            candidate_id=CANDIDATE_ID,
            category=FactCategory.SKILL,
            title="Kubernetes",
            evidence=(_span("Python experience"),),
        )
        result = normalizer.normalize([fact])
        assert result[0].allowed_for_application is False

    def test_verifiable_fact_stays_allowed(self) -> None:
        normalizer = FactNormalizer()
        fact = _fact("Python")
        result = normalizer.normalize([fact])
        assert result[0].allowed_for_application is True

    def test_normalize_dedupes_and_splits_together(self) -> None:
        normalizer = FactNormalizer()
        facts = [
            _fact("Python and FastAPI"),
            _fact("Python and FastAPI"),
            _fact("GCP"),
        ]
        result = normalizer.normalize(facts)
        titles = sorted(f.title for f in result)
        assert titles == ["FastAPI", "GCP", "Python"]

    def test_normalize_is_idempotent(self) -> None:
        normalizer = FactNormalizer()
        facts = [_fact("Python and FastAPI"), _fact("Python")]
        once = normalizer.normalize(facts)
        twice = normalizer.normalize(once)
        assert sorted(f.title for f in once) == sorted(
            f.title for f in twice
        )
