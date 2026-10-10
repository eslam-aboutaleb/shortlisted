"""Retrieval budget and the minimality gate.

The budget and the minimality gate are pinned down here:

* **The budget is a hard cap.** Facts are walked in
  descending score order and included whole while they
  fit; the walk stops at the first fact that would
  exceed the budget. Nothing is truncated mid-span.
* **Every included item is source-labelled.** A fact
  with no evidence is untraceable, so it is dropped
  and reported - never included, even when it would
  fit.
"""

from __future__ import annotations

import pytest

from app.domain.candidate.career import (
    EvidenceKind,
    EvidenceSpan,
    FactCategory,
    FactOrigin,
    RetrievedFact,
)
from app.domain.common.ids import FactId
from app.infrastructure.retrieval.budget import (
    RetrievalBudget,
    assemble_context,
    count_whitespace_tokens,
    fact_text,
)

pytestmark = pytest.mark.unit

RESUME_ID = "resume-1"


def _span(
    excerpt: str,
    *,
    start: int = 0,
    source_id: str = RESUME_ID,
) -> EvidenceSpan:
    return EvidenceSpan(
        source_id=source_id,
        source_kind=EvidenceKind.CV_TEXT,
        start=start,
        end=start + len(excerpt),
        excerpt=excerpt,
    )


def _fact(
    fact_id: str,
    title: str,
    *,
    score: float = 1.0,
    organization: str | None = None,
    description: str | None = None,
    evidence: tuple[EvidenceSpan, ...] | None = None,
) -> RetrievedFact:
    return RetrievedFact(
        fact_id=FactId(fact_id),
        category=FactCategory.SKILL,
        title=title,
        organization=organization,
        description=description,
        months_duration=None,
        origin=FactOrigin.CV,
        confidence=1.0,
        score=score,
        evidence=(_span(title),) if evidence is None else evidence,
    )


class TestBudgetCap:
    def test_over_budget_keeps_highest_scoring(self) -> None:
        facts = [
            _fact("f1", "Python developer", score=0.9),
            _fact("f2", "FastAPI backend engineer", score=0.8),
            _fact("f3", "GCP cloud architect", score=0.7),
        ]
        context = assemble_context(facts, budget=5)
        assert [f.fact_id for f in context.facts] == [
            FactId("f1"),
            FactId("f2"),
        ]
        assert context.total_tokens == 5
        assert context.total_tokens <= context.budget
        assert [f.fact_id for f in context.dropped_over_budget] == [FactId("f3")]

    def test_input_order_does_not_matter(self) -> None:
        """Selection follows score, not the order retrieval returned."""
        facts = [
            _fact("f3", "GCP cloud architect", score=0.7),
            _fact("f1", "Python developer", score=0.9),
            _fact("f2", "FastAPI backend engineer", score=0.8),
        ]
        context = assemble_context(facts, budget=5)
        assert [f.fact_id for f in context.facts] == [
            FactId("f1"),
            FactId("f2"),
        ]

    def test_walk_stops_at_first_over_budget_fact(self) -> None:
        """A small fact after an over-budget one is not rescued."""
        facts = [
            _fact("f1", "one two three four", score=0.9),
            _fact("f2", "five six seven eight", score=0.8),
            _fact("f3", "nine", score=0.7),
        ]
        context = assemble_context(facts, budget=5)
        # f1 fits (4 <= 5); f2 would exceed (4 > 1), so the walk
        # stops - f3 is small but is never reached.
        assert [f.fact_id for f in context.facts] == [FactId("f1")]
        assert {f.fact_id for f in context.dropped_over_budget} == {
            FactId("f2"),
            FactId("f3"),
        }

    def test_single_fact_larger_than_budget_yields_empty_selection(
        self,
    ) -> None:
        """A fact that cannot fit whole is dropped, not truncated."""
        fact = _fact("f1", "Python developer engineer", score=0.9)
        context = assemble_context([fact], budget=2)
        assert context.facts == ()
        assert context.total_tokens == 0
        assert [f.fact_id for f in context.dropped_over_budget] == [FactId("f1")]

    def test_empty_input_yields_empty_context(self) -> None:
        context = assemble_context([], budget=10)
        assert context.facts == ()
        assert context.total_tokens == 0
        assert context.dropped_over_budget == ()
        assert context.dropped_unlabelled == ()

    def test_negative_budget_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="non-negative"):
            assemble_context([], budget=-1)


class TestMinimalityGate:
    def test_unlabelled_fact_is_excluded_even_when_under_budget(self) -> None:
        """Evidence, not score, gates inclusion."""
        labelled = _fact("f1", "Python", score=0.5)
        unlabelled = _fact("f2", "FastAPI", score=0.99, evidence=())
        context = assemble_context([labelled, unlabelled], budget=10)
        assert [f.fact_id for f in context.facts] == [FactId("f1")]
        assert [f.fact_id for f in context.dropped_unlabelled] == [FactId("f2")]
        assert context.dropped_over_budget == ()

    def test_unlabelled_fact_consumes_no_budget(self) -> None:
        unlabelled = _fact(
            "f1",
            "Python developer engineer",
            score=0.9,
            evidence=(),
        )
        labelled = _fact("f2", "FastAPI", score=0.8)
        context = assemble_context([unlabelled, labelled], budget=2)
        assert [f.fact_id for f in context.facts] == [FactId("f2")]
        assert context.total_tokens == 1


class TestProvenance:
    def test_every_item_maps_back_to_a_source_location(self) -> None:
        facts = [
            _fact("f1", "Python", score=0.9),
            _fact("f2", "FastAPI", score=0.8),
        ]
        context = assemble_context(facts, budget=10)
        assert all(f.evidence for f in context.facts)
        assert len(context.provenance) == len(context.facts)
        for item, fact in zip(context.provenance, context.facts, strict=True):
            assert item.fact_id == fact.fact_id
            assert item.spans, "a selected item must carry at least one source span"
            for span in item.spans:
                assert span.source_id == RESUME_ID
                assert 0 <= span.start < span.end
                assert span.excerpt

    def test_provenance_carries_char_spans_and_excerpts(self) -> None:
        excerpt = "Senior Python developer"
        fact = _fact("f1", "Python", evidence=(_span(excerpt, start=42),))
        context = assemble_context([fact], budget=10)
        (item,) = context.provenance
        (ref,) = item.spans
        assert ref.source_id == RESUME_ID
        assert ref.source_kind is EvidenceKind.CV_TEXT
        assert (ref.start, ref.end) == (42, 42 + len(excerpt))
        assert ref.excerpt == excerpt

    def test_multiple_spans_are_all_recorded(self) -> None:
        fact = _fact(
            "f1",
            "Python",
            evidence=(_span("first"), _span("second", start=10)),
        )
        context = assemble_context([fact], budget=10)
        (item,) = context.provenance
        assert len(item.spans) == 2


class TestTokenizer:
    def test_tokenizer_is_injectable(self) -> None:
        def char_count(text: str) -> int:
            return len(text)

        fact = _fact("f1", "abc")
        tight = assemble_context([fact], budget=2, tokenizer=char_count)
        assert tight.facts == ()
        loose = assemble_context([fact], budget=3, tokenizer=char_count)
        assert [f.fact_id for f in loose.facts] == [FactId("f1")]

    def test_default_tokenizer_counts_whitespace_words(self) -> None:
        assert count_whitespace_tokens("one two  three\nfour") == 4

    def test_fact_text_joins_title_organization_description(self) -> None:
        fact = _fact(
            "f1",
            "Python",
            organization="Acme",
            description="web frameworks",
        )
        assert fact_text(fact) == "Python Acme web frameworks"


class TestDeterminism:
    def test_same_inputs_produce_same_output(self) -> None:
        facts = [
            _fact("f1", "Python developer", score=0.9),
            _fact("f2", "FastAPI backend engineer", score=0.8),
            _fact("f3", "GCP cloud architect", score=0.7),
            _fact("f4", "Docker", score=0.6, evidence=()),
        ]
        first = assemble_context(facts, budget=5)
        second = assemble_context(facts, budget=5)
        assert first == second

    def test_ties_break_stably_by_fact_id(self) -> None:
        facts = [
            _fact("f2", "FastAPI", score=0.5),
            _fact("f1", "Python", score=0.5),
        ]
        context = assemble_context(facts, budget=10)
        assert [f.fact_id for f in context.facts] == [
            FactId("f1"),
            FactId("f2"),
        ]


class TestRetrievalBudgetClass:
    def test_class_api_matches_function_api(self) -> None:
        facts = [_fact("f1", "Python developer", score=0.9)]
        via_class = RetrievalBudget(budget=2).assemble(facts)
        via_function = assemble_context(facts, budget=2)
        assert via_class == via_function

    def test_budget_property(self) -> None:
        budget = RetrievalBudget(budget=7)
        assert budget.budget == 7

    def test_result_is_frozen(self) -> None:
        context = assemble_context([_fact("f1", "Python")], budget=10)
        with pytest.raises(AttributeError):
            context.total_tokens = 0  # type: ignore[misc]
