"""The deterministic near-exact tier of the answer path.

An answer the candidate already gave for a near-identical question is
the cheapest and most auditable answer there is: it is the
candidate's own approved text, it costs no embedding call and no
model call, and its score is a token comparison a reviewer can re-run
by hand. This module is that tier and nothing else.

The tier is conservative on purpose. Two thresholds separate a
confident reuse from a near miss:

* at or above `exact_min` the two labels are the same question asked
  another way, and the answer is reused as it stands;
* between `near_min` and `exact_min` the match is near enough to
  surface and too far to trust, so it is served flagged for
  adaptation - a draft the candidate confirms, never text to send;
* below `near_min` there is no match at all, and the caller falls
  through to semantic retrieval.

A wrong banked answer is worse than no banked answer, because it
reaches an employer looking like the candidate's own words.

Stdlib only: `difflib.SequenceMatcher` over the normalizer's tokens,
exactly as the job deduplicator does. No new dependency, no embedding
model, and no clock or randomness, so the same question always scores
the same answer.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from types import MappingProxyType
from typing import Final

from app.domain.common.errors import PermanentError
from app.domain.common.text_norm import DEFAULT_NORMALIZER, TextNormalizer
from app.domain.ports import FieldKind

#: The score at or above which a match is the same question asked
#: another way, and is reused as it stands.
FUZZY_EXACT_MIN: Final[float] = 90.0

#: The score below which there is no match, and the caller falls
#: through to the semantic tier.
FUZZY_NEAR_MIN: Final[float] = 75.0

#: What a same-shape record is worth, per control kind. Free-text and
#: choice controls hold the prose the bank stores, so an answer
#: recorded for the same control kind is evidence it answers this
#: question too; structured controls hold values the bank never
#: carries, and an unknown kind prefers nothing. Every entry is a
#: preference and never a match: a bonus can lift a near miss across
#: `FUZZY_NEAR_MIN`, and it never decides adaptation on its own.
_DEFAULT_KIND_BONUS: Mapping[FieldKind, float] = MappingProxyType(
    {
        FieldKind.TEXT: 4.0,
        FieldKind.TEXTAREA: 6.0,
        FieldKind.SELECT: 5.0,
        FieldKind.MULTISELECT: 5.0,
        FieldKind.RADIO: 5.0,
        FieldKind.CHECKBOX: 5.0,
        FieldKind.EMAIL: 0.0,
        FieldKind.PHONE: 0.0,
        FieldKind.URL: 0.0,
        FieldKind.DATE: 0.0,
        FieldKind.FILE: 0.0,
        FieldKind.UNKNOWN: 0.0,
    }
)


class TokenSortScorer:
    """Token-sort-ratio similarity, stdlib only.

    Both sides are normalised, split into the normalizer's
    de-duplicated token set, sorted and compared character by
    character. Sorting is what makes the score order-independent:
    "years of Python" and "Python years of" are the same question, and
    a matcher that ranked them differently would let phrasing alone
    decide whether an answer is reused or regenerated.
    """

    def __init__(self, *, normalizer: TextNormalizer = DEFAULT_NORMALIZER) -> None:
        self._normalizer = normalizer

    def score(self, left: str, right: str) -> float:
        """Similarity in [0, 100], or 0 when either side has no tokens."""
        sorted_left = self._sorted_tokens(left)
        sorted_right = self._sorted_tokens(right)
        if not sorted_left or not sorted_right:
            return 0.0
        return SequenceMatcher(None, sorted_left, sorted_right).ratio() * 100.0

    def best_score(self, query: str, labels: Iterable[str]) -> float:
        """The highest score any of `labels` earns, and 0 for no labels.

        Every label the caller passes is a way of asking the same
        question, so the best of them is the match; a caller with no
        labels to try has nothing to match and scores zero, which the
        tier refuses.
        """
        best = 0.0
        for label in labels:
            best = max(best, self.score(query, label))
        return best

    def _sorted_tokens(self, text: str) -> str:
        return " ".join(sorted(self._normalizer.tokens(text)))


@dataclass(frozen=True, slots=True)
class FieldKindPreference:
    """The score bonus a record earns for sharing the question's kind."""

    bonuses: Mapping[FieldKind, float] = _DEFAULT_KIND_BONUS

    def for_kind(self, kind: FieldKind) -> float:
        """The bonus for `kind`, and 0 for a kind the table does not name."""
        return float(self.bonuses.get(kind, 0.0))


@dataclass(frozen=True, slots=True)
class FuzzyMatchResult:
    """One match the tier is willing to surface.

    `raw_score` is the similarity before any field-kind bonus, and it
    is what decides `adapted`: a bonus is evidence about the shape of
    the record, not about how alike the two questions are, so it can
    lift a near miss into the tier but can never turn a near miss into
    an exact one.
    """

    score: float
    raw_score: float
    adapted: bool


@dataclass(frozen=True, slots=True)
class FuzzyTier:
    """The tier's policy: two thresholds, a scorer, a preference table.

    Both thresholds are supplied by the construction site rather than
    read from settings, because the application layer may not read
    settings and because a threshold an operator moved without looking
    would silently change which answers get reused.
    """

    exact_min: float = FUZZY_EXACT_MIN
    near_min: float = FUZZY_NEAR_MIN
    scorer: TokenSortScorer = field(default_factory=TokenSortScorer)
    kind_preference: FieldKindPreference = field(default_factory=FieldKindPreference)

    def __post_init__(self) -> None:
        for name, value in (("exact_min", self.exact_min), ("near_min", self.near_min)):
            if not 0.0 <= value <= 100.0:
                raise PermanentError(
                    f"{name} must be within [0, 100]",
                    details={name: value},
                )
        if self.near_min > self.exact_min:
            raise PermanentError(
                "near_min must not exceed exact_min",
                details={"near_min": self.near_min, "exact_min": self.exact_min},
            )

    def evaluate(
        self,
        raw_score: float,
        *,
        bonus: float = 0.0,
        adapted: bool = False,
    ) -> FuzzyMatchResult | None:
        """The verdict on one raw score, or `None` when it falls short.

        `adapted` carries what the raw score cannot know - an answer
        banked for another employer is a draft whatever its score -
        and a raw score below `exact_min` contributes its own.
        """
        score = min(100.0, raw_score + bonus)
        if score < self.near_min:
            return None
        return FuzzyMatchResult(
            score=score,
            raw_score=raw_score,
            adapted=adapted or raw_score < self.exact_min,
        )


__all__ = [
    "FUZZY_EXACT_MIN",
    "FUZZY_NEAR_MIN",
    "FieldKindPreference",
    "FuzzyMatchResult",
    "FuzzyTier",
    "TokenSortScorer",
]
