"""The `FitScore` domain model (spec §15).

The structured result of fit analysis: a score, a
confidence, and the human-readable evidence behind
both. The score is never the sole decision mechanism
(spec §15): hard constraints, salary, location,
seniority and user preferences all feed the final
ranking, and a posting with hard
failures can still carry a high semantic score — the
hard failures are what the cascade filters on.

Since v2 the analysis also carries the
five-dimension rubric (``cv_match``, ``target_alignment``,
``compensation``, ``cultural_signals``, ``red_flags``),
each scored 1-5 with an evidence tier. The 0-100
``fit_score`` stays the primary ranking signal; the
dimensions are the auditable breakdown behind it.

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
* When ``dimension_scores`` is non-empty, the tier aggregate is the
  ceiling a stated ``confidence`` cannot exceed, so a v2 analysis can
  never state a confidence its own evidence tiers do not support — and
  the tiers never *raise* what the analysis stated.
* Every collection is a tuple, so the model is frozen
  and value-comparable.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal

from app.domain.common.errors import PermanentError
from app.domain.job_search.sponsorship import SponsorshipSignal, SponsorshipTier

#: The score is a percentage of fit.
MAX_FIT_SCORE = 100

#: The five scoring dimensions of the fit rubric.
DIMENSION_CV_MATCH = "cv_match"
DIMENSION_TARGET_ALIGNMENT = "target_alignment"
DIMENSION_COMPENSATION = "compensation"
DIMENSION_CULTURAL_SIGNALS = "cultural_signals"
DIMENSION_RED_FLAGS = "red_flags"

#: The closed set of dimension names. A dimension outside
#: it is a fabrication, not a new category, so it raises
#: rather than being persisted under a name no consumer
#: knows how to read.
SCORING_DIMENSIONS: frozenset[str] = frozenset(
    {
        DIMENSION_CV_MATCH,
        DIMENSION_TARGET_ALIGNMENT,
        DIMENSION_COMPENSATION,
        DIMENSION_CULTURAL_SIGNALS,
        DIMENSION_RED_FLAGS,
    }
)

EVIDENCE_SUPPORTED: Final[Literal["supported"]] = "supported"
EVIDENCE_PARTIAL: Final[Literal["partial"]] = "partial"
EVIDENCE_UNKNOWN: Final[Literal["unknown"]] = "unknown"

#: The closed set of evidence tiers.
EVIDENCE_TIERS: frozenset[str] = frozenset({EVIDENCE_SUPPORTED, EVIDENCE_PARTIAL, EVIDENCE_UNKNOWN})

#: Aggregate confidence mapped from the
#: Low/Medium/High tiers. These are evidence-support
#: levels, not probabilities of hire: High means every
#: dimension traces to evidence, not that the candidate
#: will be hired.
CONFIDENCE_LOW = 0.2
CONFIDENCE_MEDIUM = 0.5
CONFIDENCE_HIGH = 0.9

#: The `red_flags` score each sponsorship tier earns. The dimension is
#: an eligibility-gap dimension, so a posting that states it sponsors
#: carries no eligibility gap at all and a posting that states it does
#: not carries the largest one there is. Silence sits in the middle:
#: it is not a gap the posting opened, it is a gap nobody closed, so
#: it is scored unknown rather than good or bad.
RED_FLAGS_SPONSORSHIP_OFFER = 5
RED_FLAGS_SPONSORSHIP_REFUSAL = 1
RED_FLAGS_SPONSORSHIP_SILENCE = 3

#: The `confidence` a `FitScore` was built without. It is not ``0.0``:
#: an analysis that states zero confidence has said something, and a
#: tier derivation must never raise what it said. Only the default
#: marks "unstated"; no probability can take this value, so the bounds
#: check still rejects anything a caller states outside ``[0, 1]``.
UNSTATED_CONFIDENCE: Final[float] = -1.0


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
class DimensionScore:
    """One dimension of the five-dimension rubric (v2).

    ``score`` is the 1-5 judgment of the dimension;
    ``evidence_tier`` says how well the evidence supports
    that judgment, and ``evidence`` cites the career-fact
    ids or verbatim posting quotes the judgment traces
    to. ``gaps`` are the concrete checks that could change
    the score, so a reviewer knows what would move it.

    The tier is the trust boundary: a dimension may only
    be ``supported`` when its evidence is non-empty, and
    an unchecked dimension is never ``supported`` merely
    because no problem was found.
    """

    dimension: str
    score: int
    evidence_tier: Literal["supported", "partial", "unknown"]
    evidence: tuple[str, ...] = ()
    gaps: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.dimension not in SCORING_DIMENSIONS:
            raise PermanentError(
                f"dimension must be one of {sorted(SCORING_DIMENSIONS)}, got {self.dimension!r}",
                details={"field": "dimension", "value": self.dimension},
            )
        if not 1 <= self.score <= 5:
            raise PermanentError(
                f"score must be in [1, 5], got {self.score}",
                details={"field": "score", "value": self.score},
            )
        if self.evidence_tier not in EVIDENCE_TIERS:
            raise PermanentError(
                f"evidence_tier must be one of {sorted(EVIDENCE_TIERS)}, "
                f"got {self.evidence_tier!r}",
                details={"field": "evidence_tier", "value": self.evidence_tier},
            )
        object.__setattr__(self, "evidence", _string_tuple(self.evidence, "evidence"))
        object.__setattr__(self, "gaps", _string_tuple(self.gaps, "gaps"))

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe lossless serialization."""
        return {
            "dimension": self.dimension,
            "score": self.score,
            "evidence_tier": self.evidence_tier,
            "evidence": list(self.evidence),
            "gaps": list(self.gaps),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> DimensionScore:
        """Rebuild from :meth:`to_dict` output.

        A missing key or a wrong type is a defect and
        raises; an invalid dimension, score or tier is
        caught by the constructor's own invariants.
        """
        if not isinstance(data, Mapping):
            raise PermanentError(
                "a DimensionScore payload must be a mapping",
                details={"type": type(data).__name__},
            )
        try:
            return cls(
                dimension=data["dimension"],
                score=int(data["score"]),
                evidence_tier=data["evidence_tier"],
                evidence=_string_tuple(data.get("evidence"), "evidence"),
                gaps=_string_tuple(data.get("gaps"), "gaps"),
            )
        except (TypeError, ValueError, KeyError) as exc:
            raise PermanentError(f"invalid DimensionScore payload: {exc}") from exc


def _dimension_tuple(
    value: Sequence[DimensionScore | Mapping[str, Any]] | DimensionScore | Mapping[str, Any] | None,
    field: str,
) -> tuple[DimensionScore, ...]:
    """Coerce dimension scores to a tuple of `DimensionScore`.

    A mapping entry is rebuilt through `DimensionScore.from_dict`,
    so a payload straight from the LLM boundary constructs the
    value object instead of persisting raw dicts. Anything else
    is a defect: coercing it to a string would silently persist
    a wrong shape, so it raises.
    """
    if value is None:
        return ()
    if isinstance(value, (DimensionScore, Mapping)):
        value = (value,)
    items: list[DimensionScore] = []
    for item in value:
        if isinstance(item, DimensionScore):
            items.append(item)
        elif isinstance(item, Mapping):
            items.append(DimensionScore.from_dict(item))
        else:
            raise PermanentError(
                f"{field} entries must be DimensionScore or mappings",
                details={
                    "field": field,
                    "entry": repr(item),
                    "type": type(item).__name__,
                },
            )
    return tuple(items)


def _capped_confidence(stated: float, dimension_scores: Sequence[DimensionScore]) -> float:
    """The confidence a rubric carries, as a ceiling over a stated one.

    The tiers are the checkable quantity — a ``supported`` dimension
    must cite evidence and an unchecked dimension is never
    ``supported`` — so the aggregate they map to is the ceiling a
    stated ``confidence`` cannot exceed: the derivation may lower it,
    never raise it. A caller that stated none (``UNSTATED_CONFIDENCE``)
    gets the derived level outright, which is how a rubric attached to
    an analysis built elsewhere still reads as ``CONFIDENCE_LOW``
    rather than as no confidence at all.
    """
    derived = aggregate_confidence(dimension_scores)
    if stated == UNSTATED_CONFIDENCE:
        return derived
    return min(_probability(stated, "confidence"), derived)


def aggregate_confidence(dimension_scores: Sequence[DimensionScore]) -> float:
    """Derive the aggregate confidence from dimension evidence tiers.

    The rubric derives its confidence from the per-dimension
    evidence tiers — never from a numeric probability of hire —
    and this maps those tiers onto ``[0, 1]`` for the existing
    ``FitScore.confidence`` field:

    * ``CONFIDENCE_LOW`` — ``cv_match`` or ``target_alignment``
      is ``unknown``, or at least two dimensions are ``unknown``.
    * ``CONFIDENCE_MEDIUM`` — no Low condition holds, but some
      dimension is ``partial`` or ``unknown``.
    * ``CONFIDENCE_HIGH`` — every dimension is ``supported``.

    A dimension the caller did not score is unchecked, and an
    unchecked dimension can never be ``supported``: missing
    dimensions count as ``unknown``. An empty input is a defect —
    confidence cannot be derived from nothing — so it raises
    rather than returning a number that looks like an answer.
    """
    if not dimension_scores:
        raise PermanentError(
            "confidence cannot be derived from no dimension scores",
            details={"field": "dimension_scores"},
        )
    tiers: dict[str, str] = {}
    for dimension_score in dimension_scores:
        if dimension_score.dimension in tiers:
            raise PermanentError(
                "duplicate dimension score",
                details={
                    "field": "dimension_scores",
                    "dimension": dimension_score.dimension,
                },
            )
        tiers[dimension_score.dimension] = dimension_score.evidence_tier
    for dimension in SCORING_DIMENSIONS:
        tiers.setdefault(dimension, EVIDENCE_UNKNOWN)
    unknown = sum(1 for tier in tiers.values() if tier == EVIDENCE_UNKNOWN)
    if (
        tiers[DIMENSION_CV_MATCH] == EVIDENCE_UNKNOWN
        or tiers[DIMENSION_TARGET_ALIGNMENT] == EVIDENCE_UNKNOWN
        or unknown >= 2
    ):
        return CONFIDENCE_LOW
    if any(tier != EVIDENCE_SUPPORTED for tier in tiers.values()):
        return CONFIDENCE_MEDIUM
    return CONFIDENCE_HIGH


def red_flags_dimension(signal: SponsorshipSignal) -> DimensionScore:
    """The `red_flags` dimension as one posting's sponsorship reads it.

    The dimension's documented purpose already includes eligibility
    gaps, and a posting's own statement about sponsoring
    work authorization is exactly one: the score is 5 on an offer, 1
    on a refusal, and 3 on silence, and the tier is `supported` for
    the two the posting actually spoke about — each citing the phrase
    it decided on — and `unknown` for the one it did not. An unchecked
    dimension is never `supported`, so silence earns no evidence and
    instead earns a gap.

    Read this alongside the confidence derivation: `FitScore` computes
    its confidence from the dimensions it carries, and an analysis
    carrying only this one derives `CONFIDENCE_LOW`, because the other
    four count as unchecked. Attach it to an analysis that carries the
    full rubric, or be explicit that the confidence is low because the
    rest is missing.
    """
    if signal.tier is SponsorshipTier.OFFER:
        return DimensionScore(
            dimension=DIMENSION_RED_FLAGS,
            score=RED_FLAGS_SPONSORSHIP_OFFER,
            evidence_tier=EVIDENCE_SUPPORTED,
            evidence=(_sponsorship_citation(signal, "offers"),),
        )
    if signal.tier is SponsorshipTier.REFUSAL:
        return DimensionScore(
            dimension=DIMENSION_RED_FLAGS,
            score=RED_FLAGS_SPONSORSHIP_REFUSAL,
            evidence_tier=EVIDENCE_SUPPORTED,
            evidence=(_sponsorship_citation(signal, "refuses"),),
            gaps=("the posting states it does not sponsor work authorization",),
        )
    return DimensionScore(
        dimension=DIMENSION_RED_FLAGS,
        score=RED_FLAGS_SPONSORSHIP_SILENCE,
        evidence_tier=EVIDENCE_UNKNOWN,
        gaps=("the posting does not state whether it sponsors work authorization",),
    )


def _sponsorship_citation(signal: SponsorshipSignal, verb: str) -> str:
    """The decisive phrase of `signal`, as a verbatim citation.

    `analyze_sponsorship` always fills `phrase` for the two tiers that
    matched something. A hand-built signal might not, so the tier's own
    value stands in rather than rendering a `None` into a citation a
    reviewer would read as text.
    """
    phrase = signal.phrase if signal.phrase is not None else signal.tier.value
    return f'the posting {verb} work-authorization sponsorship: "{phrase}"'


@dataclass(frozen=True, slots=True)
class FitScore:
    """The structured fit analysis of one posting (spec §15).

    ``hard_failures`` are the required requirements the
    candidate provably lacks; they are a filter, not a
    score deduction. ``required_match`` and
    ``preferred_match`` are the fractions of the posting's
    required and preferred requirements the candidate
    satisfies.     ``evidence_fact_ids`` point at the career
    facts the analysis was grounded in, so a reviewer can
    trace every claim. ``dimension_scores`` is the v2
    five-dimension breakdown: it defaults to empty so a
    v1 analysis is unchanged, and when present the tier
    aggregate caps ``confidence`` — it may lower what the
    caller stated, never raise it (see
    :func:`aggregate_confidence`). A caller that states no
    confidence at all gets the derived level.
    """

    fit_score: int = 0
    confidence: float = UNSTATED_CONFIDENCE
    strengths: tuple[str, ...] = ()
    gaps: tuple[str, ...] = ()
    hard_failures: tuple[str, ...] = ()
    required_match: float = 0.0
    preferred_match: float = 0.0
    explanations: tuple[str, ...] = ()
    evidence_fact_ids: tuple[str, ...] = ()
    dimension_scores: tuple[DimensionScore, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "fit_score", _clamp_score(self.fit_score))
        stated = self.confidence
        if self.dimension_scores:
            confidence = _capped_confidence(stated, self.dimension_scores)
        else:
            confidence = 0.0 if stated == UNSTATED_CONFIDENCE else stated
        object.__setattr__(self, "confidence", _probability(confidence, "confidence"))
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
        object.__setattr__(
            self,
            "dimension_scores",
            _dimension_tuple(self.dimension_scores, "dimension_scores"),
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
            "dimension_scores": [dimension.to_dict() for dimension in self.dimension_scores],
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
                dimension_scores=_dimension_tuple(data.get("dimension_scores"), "dimension_scores"),
            )
        except (TypeError, ValueError) as exc:
            raise PermanentError(f"invalid FitScore payload: {exc}") from exc


__all__ = [
    "CONFIDENCE_HIGH",
    "CONFIDENCE_LOW",
    "CONFIDENCE_MEDIUM",
    "DIMENSION_COMPENSATION",
    "DIMENSION_CULTURAL_SIGNALS",
    "DIMENSION_CV_MATCH",
    "DIMENSION_RED_FLAGS",
    "DIMENSION_TARGET_ALIGNMENT",
    "EVIDENCE_PARTIAL",
    "EVIDENCE_SUPPORTED",
    "EVIDENCE_TIERS",
    "EVIDENCE_UNKNOWN",
    "MAX_FIT_SCORE",
    "RED_FLAGS_SPONSORSHIP_OFFER",
    "RED_FLAGS_SPONSORSHIP_REFUSAL",
    "RED_FLAGS_SPONSORSHIP_SILENCE",
    "SCORING_DIMENSIONS",
    "UNSTATED_CONFIDENCE",
    "DimensionScore",
    "FitScore",
    "aggregate_confidence",
    "red_flags_dimension",
]
