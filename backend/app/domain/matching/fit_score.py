"""The `FitScore` domain model (spec §15).

The structured result of fit analysis: a score, a
confidence, and the human-readable evidence behind
both. The score is never the sole decision mechanism
(spec §15): hard constraints, salary, location,
seniority and user preferences all feed the final
ranking (Plan 05 Task 5), and a posting with hard
failures can still carry a high semantic score — the
hard failures are what the cascade filters on.

Invariants enforced at construction, not at call
sites:

* ``fit_score`` is clamped to ``[0, 100]``. It is a
  percentage assembled from several signals; a caller
  that computes 105 from weighted components has made
  an arithmetic slip, not a decision, so the value is
  clamped rather than rejected.
* ``confidence``, ``required_match`` and
  ``preferred_match`` are probabilities and must be in
  ``[0, 1]``; out-of-range is a defect, so it raises.
* Every collection is a tuple, so the model is frozen
  and value-comparable.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.domain.common.errors import PermanentError

#: The score is a percentage of fit.
MAX_FIT_SCORE = 100


def _clamp_score(value: int) -> int:
    """Clamp a computed score onto ``[0, 100]``."""
    if value < 0:
        return 0
    if value > MAX_FIT_SCORE:
        return MAX_FIT_SCORE
    return value


def _probability(value: float, field: str) -> float:
    """Validate a probability in ``[0, 1]``."""
    if not 0.0 <= value <= 1.0:
        raise PermanentError(
            f"{field} must be in [0, 1], got {value}",
            details={"field": field, "value": value},
        )
    return value


def _string_tuple(value: Sequence[str] | str | None, field: str) -> tuple[str, ...]:
    """Coerce a sequence of strings to a tuple of non-blank strings.

    A non-string entry is a defect rather than something to coerce: it means
    a caller passed the wrong shape, and `str(item)` would silently persist
    it. `field` names the offending field in the error.
    """
    if value is None:
        return ()
    if isinstance(value, str):
        value = (value,)
    items: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise PermanentError(
                f"{field} entries must be strings",
                details={"field": field, "entry": repr(item), "type": type(item).__name__},
            )
        if item.strip():
            items.append(item)
    return tuple(items)


@dataclass(frozen=True, slots=True)
class FitScore:
    """The structured fit analysis of one posting (spec §15).

    ``hard_failures`` are the required requirements the
    candidate provably lacks; they are a filter, not a
    score deduction. ``required_match`` and
    ``preferred_match`` are the fractions of the posting's
    required and preferred requirements the candidate
    satisfies. ``evidence_fact_ids`` point at the career
    facts the analysis was grounded in, so a reviewer can
    trace every claim.
    """

    fit_score: int = 0
    confidence: float = 0.0
    strengths: tuple[str, ...] = ()
    gaps: tuple[str, ...] = ()
    hard_failures: tuple[str, ...] = ()
    required_match: float = 0.0
    preferred_match: float = 0.0
    explanations: tuple[str, ...] = ()
    evidence_fact_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "fit_score", _clamp_score(self.fit_score))
        object.__setattr__(self, "confidence", _probability(self.confidence, "confidence"))
        object.__setattr__(
            self, "required_match", _probability(self.required_match, "required_match")
        )
        object.__setattr__(
            self, "preferred_match", _probability(self.preferred_match, "preferred_match")
        )
        object.__setattr__(self, "strengths", _string_tuple(self.strengths, "strengths"))
        object.__setattr__(self, "gaps", _string_tuple(self.gaps, "gaps"))
        object.__setattr__(
            self, "hard_failures", _string_tuple(self.hard_failures, "hard_failures")
        )
        object.__setattr__(self, "explanations", _string_tuple(self.explanations, "explanations"))
        object.__setattr__(
            self,
            "evidence_fact_ids",
            _string_tuple(self.evidence_fact_ids, "evidence_fact_ids"),
        )

    @property
    def is_acceptable(self) -> bool:
        """True when no hard constraint was violated.

        A fit score is a ranking signal; hard failures are
        a veto. A posting with hard failures is never
        acceptable, whatever its score says.
        """
        return not self.hard_failures

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe lossless serialization."""
        return {
            "fit_score": self.fit_score,
            "confidence": self.confidence,
            "strengths": list(self.strengths),
            "gaps": list(self.gaps),
            "hard_failures": list(self.hard_failures),
            "required_match": self.required_match,
            "preferred_match": self.preferred_match,
            "explanations": list(self.explanations),
            "evidence_fact_ids": list(self.evidence_fact_ids),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FitScore:
        """Rebuild from :meth:`to_dict` output.

        Unknown keys are ignored so a newer analysis can
        be read by an older build; a wrong type for a
        known key is a defect and raises.
        """
        if not isinstance(data, Mapping):
            raise PermanentError(
                "a FitScore payload must be a mapping",
                details={"type": type(data).__name__},
            )
        try:
            return cls(
                fit_score=int(data.get("fit_score", 0)),
                confidence=float(data.get("confidence", 0.0)),
                strengths=_string_tuple(data.get("strengths"), "strengths"),
                gaps=_string_tuple(data.get("gaps"), "gaps"),
                hard_failures=_string_tuple(data.get("hard_failures"), "hard_failures"),
                required_match=float(data.get("required_match", 0.0)),
                preferred_match=float(data.get("preferred_match", 0.0)),
                explanations=_string_tuple(data.get("explanations"), "explanations"),
                evidence_fact_ids=_string_tuple(data.get("evidence_fact_ids"), "evidence_fact_ids"),
            )
        except (TypeError, ValueError) as exc:
            raise PermanentError(f"invalid FitScore payload: {exc}") from exc


__all__ = ["MAX_FIT_SCORE", "FitScore"]
