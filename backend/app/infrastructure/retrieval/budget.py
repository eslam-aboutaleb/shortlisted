"""Retrieval budget and the minimality gate (sub-plan 2.3.5).

Retrieval is not "everything relevant" - it is "as much as fits,
and nothing untraceable". Two rules govern context assembly:

* **Hard token cap.** Facts are walked in descending score order
  and included whole while they fit; the walk stops at the first
  fact that would exceed the budget. A fact is never truncated
  mid-span: it is in the context or it is not, so a single fact
  larger than the whole budget yields an empty selection.
* **Source-labelling assertion (minimality/traceability).** Every
  included item must carry evidence. A fact with an empty evidence
  tuple is dropped and reported: an untraceable chunk cannot be
  cited, so it cannot be used in an application.

The tokenizer is injectable and deterministic, so the budget is
reproducible in tests and in production alike.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from app.domain.candidate.career import EvidenceKind, RetrievedFact
from app.domain.common.ids import FactId

#: Estimates the token cost of a text. Deterministic and injectable
#: so tests can count with a trivial function.
Tokenizer = Callable[[str], int]


def count_whitespace_tokens(text: str) -> int:
    """Default tokenizer: whitespace-separated words."""
    return len(text.split())


def fact_text(fact: RetrievedFact) -> str:
    """The text of a fact - what the budget is spent on.

    Evidence spans are provenance, not content: they are recorded
    in the result, never budgeted.
    """
    parts = [fact.title]
    if fact.organization:
        parts.append(fact.organization)
    if fact.description:
        parts.append(fact.description)
    return " ".join(parts)


@dataclass(frozen=True, slots=True)
class SourceRef:
    """One addressable location in the source material."""

    source_id: str
    source_kind: EvidenceKind
    start: int
    end: int
    excerpt: str


@dataclass(frozen=True, slots=True)
class ItemProvenance:
    """Where one selected fact came from."""

    fact_id: FactId
    spans: tuple[SourceRef, ...]


@dataclass(frozen=True, slots=True)
class AssembledContext:
    """A budget-respecting, fully traceable selection of facts."""

    #: Selected facts, highest score first.
    facts: tuple[RetrievedFact, ...]
    #: Provenance for each selected fact, aligned with ``facts``.
    provenance: tuple[ItemProvenance, ...]
    #: Estimated tokens spent by ``facts``.
    total_tokens: int
    #: The hard cap the assembly respected.
    budget: int
    #: Labelled facts that did not fit (the walk stops at the first).
    dropped_over_budget: tuple[RetrievedFact, ...]
    #: Facts with no evidence: untraceable, so never included.
    dropped_unlabelled: tuple[RetrievedFact, ...]

    @property
    def remaining_tokens(self) -> int:
        """Budget left after the selected facts."""
        return self.budget - self.total_tokens


class RetrievalBudget:
    """Assembles a context under a hard token budget.

    The budget is spent on a fact's own text (title, organization
    and description); evidence is recorded as provenance, not
    budgeted.
    """

    def __init__(
        self,
        budget: int,
        *,
        tokenizer: Tokenizer = count_whitespace_tokens,
    ) -> None:
        if budget < 0:
            raise ValueError(f"budget must be non-negative, got {budget}")
        self._budget = budget
        self._tokenizer = tokenizer

    @property
    def budget(self) -> int:
        """The hard cap, in estimated tokens."""
        return self._budget

    def assemble(self, facts: Sequence[RetrievedFact]) -> AssembledContext:
        """Select facts under the budget, in descending score order.

        Ties break by fact id, so the same input always yields the
        same context. An unlabelled fact is dropped and reported but
        consumes no budget; the walk stops at the first labelled
        fact that would exceed the remaining budget, and every
        labelled fact after that point is reported as over-budget.
        """
        ordered = sorted(facts, key=lambda fact: (-fact.score, fact.fact_id))
        selected: list[RetrievedFact] = []
        provenance: list[ItemProvenance] = []
        dropped_over_budget: list[RetrievedFact] = []
        dropped_unlabelled: list[RetrievedFact] = []
        total_tokens = 0
        remaining = self._budget
        stopped = False
        for fact in ordered:
            if not fact.evidence:
                dropped_unlabelled.append(fact)
                continue
            if stopped:
                dropped_over_budget.append(fact)
                continue
            cost = self._tokenizer(fact_text(fact))
            if cost > remaining:
                stopped = True
                dropped_over_budget.append(fact)
                continue
            selected.append(fact)
            provenance.append(_provenance(fact))
            total_tokens += cost
            remaining -= cost
        return AssembledContext(
            facts=tuple(selected),
            provenance=tuple(provenance),
            total_tokens=total_tokens,
            budget=self._budget,
            dropped_over_budget=tuple(dropped_over_budget),
            dropped_unlabelled=tuple(dropped_unlabelled),
        )


def _provenance(fact: RetrievedFact) -> ItemProvenance:
    """Map a fact back to its source spans."""
    spans = tuple(
        SourceRef(
            source_id=span.source_id,
            source_kind=span.source_kind,
            start=span.start,
            end=span.end,
            excerpt=span.excerpt,
        )
        for span in fact.evidence
    )
    return ItemProvenance(fact_id=fact.fact_id, spans=spans)


def assemble_context(
    facts: Sequence[RetrievedFact],
    budget: int,
    *,
    tokenizer: Tokenizer = count_whitespace_tokens,
) -> AssembledContext:
    """One-shot assembly of ``facts`` under a hard token budget."""
    return RetrievalBudget(budget, tokenizer=tokenizer).assemble(facts)


__all__ = [
    "AssembledContext",
    "ItemProvenance",
    "RetrievalBudget",
    "SourceRef",
    "Tokenizer",
    "assemble_context",
    "count_whitespace_tokens",
    "fact_text",
]
