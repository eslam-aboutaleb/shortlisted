"""Fact normalisation for the evidence store.

Three rules keep the evidence store trustworthy
(sub-plan 2.3.2):

* **Near-duplicates collapse.** The same skill listed
  twice is one fact, and the merged fact keeps the
  richest evidence of the two.
* **Compound facts split.** "Python and FastAPI" is two
  facts, because a job asking for FastAPI must match a
  CV that lists it inside a compound line.
* **Unverifiable facts are flagged, not dropped.** A
  fact whose evidence does not contain its own claim
  stays in the store with `allowed_for_application=False`,
  so a reviewer can see it was extracted but never
  quoted to an employer.
"""

from __future__ import annotations

import re
from dataclasses import replace

from app.domain.candidate.career import CareerFact, EvidenceSpan
from app.domain.common.ids import FactId
from app.domain.common.text_norm import DEFAULT_NORMALIZER

#: Separators inside a compound fact. "Python and FastAPI",
#: "Python, FastAPI" and "Python & FastAPI" are all lists.
_COMPOUND_SPLIT_RE = re.compile(r"\s*,\s*|\s+and\s+|\s+&\s+")


def _dedupe_key(fact: CareerFact) -> str:
    """Facts are the same when their normalised title and
    category agree. Evidence is *not* part of the key: two
    mentions of the same skill with different excerpts are
    still the same fact, and the richer evidence wins."""
    return DEFAULT_NORMALIZER.similarity_key(fact.title, fact.category.value)


def _merge_evidence(left: CareerFact, right: CareerFact) -> tuple[EvidenceSpan, ...]:
    """Union of both facts' evidence, order preserved."""
    seen: set[tuple[str, int, int]] = set()
    merged: list[EvidenceSpan] = []
    for span in (*left.evidence, *right.evidence):
        key = (span.source_id, span.start, span.end)
        if key in seen:
            continue
        seen.add(key)
        merged.append(span)
    return tuple(merged)


def split_compound_fact(fact: CareerFact) -> list[CareerFact]:
    """Split a compound fact into one fact per mention.

    A single-mention fact is returned unchanged. Each part
    keeps the parent's evidence, because the whole line is
    the evidence for every part of it.
    """
    parts = [part.strip() for part in _COMPOUND_SPLIT_RE.split(fact.title) if part.strip()]
    if len(parts) <= 1:
        return [fact]
    return [
        replace(
            fact,
            id=FactId(f"{fact.id}#{index}"),
            title=part,
        )
        for index, part in enumerate(parts)
    ]


class FactNormalizer:
    """Normalises a raw extraction into a clean fact list."""

    def dedupe(self, facts: list[CareerFact]) -> list[CareerFact]:
        """Collapse near-identical facts, keeping the
        richest evidence. First-seen order is preserved."""
        by_key: dict[str, CareerFact] = {}
        order: list[str] = []
        for fact in facts:
            key = _dedupe_key(fact)
            existing = by_key.get(key)
            if existing is None:
                by_key[key] = fact
                order.append(key)
                continue
            # Same fact: keep whichever carries more evidence.
            if len(fact.evidence) > len(existing.evidence):
                by_key[key] = replace(
                    fact,
                    evidence=_merge_evidence(fact, existing),
                )
            else:
                by_key[key] = replace(
                    existing,
                    evidence=_merge_evidence(existing, fact),
                )
        return [by_key[key] for key in order]

    def _is_verifiable(self, fact: CareerFact) -> bool:
        """Whether the fact's own claim appears in its evidence.

        This is the deterministic half of truthfulness. A fact
        whose title is nowhere in its evidence is a fabrication
        or a paraphrase too far, and must not be quoted.
        """
        if not fact.evidence:
            return False
        return fact.supports(fact.title)

    def normalize(self, facts: list[CareerFact]) -> list[CareerFact]:
        """Split, dedupe, and flag unverifiable facts.

        Idempotent: normalising an already-normalised list
        changes nothing.
        """
        split: list[CareerFact] = []
        for fact in facts:
            split.extend(split_compound_fact(fact))
        deduped = self.dedupe(split)
        result: list[CareerFact] = []
        for fact in deduped:
            if self._is_verifiable(fact):
                result.append(fact)
                continue
            # Flagged, not dropped: the reviewer sees that the
            # claim was extracted but cannot be traced to the
            # source, so it is excluded from answer generation.
            result.append(replace(fact, allowed_for_application=False))
        return result


__all__ = ["FactNormalizer", "split_compound_fact"]
