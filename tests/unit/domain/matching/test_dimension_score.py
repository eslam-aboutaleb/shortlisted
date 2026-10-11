"""The `DimensionScore` value object (v2 rubric).

One scoring dimension of the career-ops five:
a 1-5 score, an evidence tier, and the citations
behind both. The invariants are enforced at
construction, matching `FitScore`: a score outside
[1, 5], an unknown tier, an unknown dimension or a
non-string citation is a defect, not something to
coerce — a wrong shape that survived construction
would reach the ranking as if it were analysis.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from typing import Any

import pytest

from app.domain.common.errors import PermanentError
from app.domain.matching.fit_score import (
    DIMENSION_CULTURAL_SIGNALS,
    DIMENSION_CV_MATCH,
    SCORING_DIMENSIONS,
    DimensionScore,
)

pytestmark = pytest.mark.unit


def _dimension(**overrides: Any) -> DimensionScore:
    """A fully-populated dimension score, with per-test overrides."""
    fields: dict[str, Any] = {
        "dimension": DIMENSION_CV_MATCH,
        "score": 4,
        "evidence_tier": "supported",
        "evidence": ("fact-1",),
        "gaps": ("confirm years of experience",),
    }
    fields.update(overrides)
    return DimensionScore(**fields)


# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------


def test_valid_construction() -> None:
    dimension = _dimension()
    assert dimension.dimension == DIMENSION_CV_MATCH
    assert dimension.score == 4
    assert dimension.evidence_tier == "supported"
    assert dimension.evidence == ("fact-1",)
    assert dimension.gaps == ("confirm years of experience",)


def test_every_scoring_dimension_is_accepted() -> None:
    for dimension in SCORING_DIMENSIONS:
        assert _dimension(dimension=dimension).dimension == dimension


def test_lists_are_coerced_to_tuples() -> None:
    dimension = DimensionScore(
        dimension=DIMENSION_CULTURAL_SIGNALS,
        score=3,
        evidence_tier="partial",
        evidence=["fact-9"],
        gaps=["verify the hiring entity"],
    )
    assert dimension.evidence == ("fact-9",)
    assert dimension.gaps == ("verify the hiring entity",)


def test_is_frozen() -> None:
    dimension = _dimension()
    with pytest.raises(FrozenInstanceError):
        dimension.score = 5  # type: ignore[misc]


def test_equality_is_value_based() -> None:
    assert _dimension() == _dimension()
    assert _dimension() != _dimension(score=3)


# ---------------------------------------------------------------------------
# Bounds
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("score", [1, 3, 5])
def test_score_accepts_the_1_to_5_interval(score: int) -> None:
    assert _dimension(score=score).score == score


@pytest.mark.parametrize("score", [0, 6, -1])
def test_score_outside_1_to_5_is_rejected(score: int) -> None:
    with pytest.raises(PermanentError) as excinfo:
        _dimension(score=score)
    assert "score" in str(excinfo.value)


@pytest.mark.parametrize("tier", ["supported", "partial", "unknown"])
def test_evidence_tier_accepts_the_three_tiers(tier: str) -> None:
    assert _dimension(evidence_tier=tier).evidence_tier == tier


@pytest.mark.parametrize("tier", ["verified", "", "SUPPORTED", "unknown "])
def test_unknown_evidence_tier_is_rejected(tier: str) -> None:
    with pytest.raises(PermanentError) as excinfo:
        _dimension(evidence_tier=tier)
    assert "evidence_tier" in str(excinfo.value)


def test_unknown_dimension_name_is_rejected() -> None:
    with pytest.raises(PermanentError) as excinfo:
        _dimension(dimension="north_star")
    assert "dimension" in str(excinfo.value)


def test_non_string_evidence_entry_is_rejected() -> None:
    with pytest.raises(PermanentError) as excinfo:
        _dimension(evidence=("fact-1", 42))  # type: ignore[arg-type]
    assert "evidence" in str(excinfo.value)


def test_non_string_gap_entry_is_rejected() -> None:
    with pytest.raises(PermanentError) as excinfo:
        _dimension(gaps=(None,))  # type: ignore[arg-type]
    assert "gaps" in str(excinfo.value)


def test_blank_citations_are_dropped() -> None:
    dimension = _dimension(evidence=("fact-1", "  "), gaps=("", "check the entity"))
    assert dimension.evidence == ("fact-1",)
    assert dimension.gaps == ("check the entity",)


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------


def test_to_dict_is_json_safe() -> None:
    assert _dimension().to_dict() == {
        "dimension": DIMENSION_CV_MATCH,
        "score": 4,
        "evidence_tier": "supported",
        "evidence": ["fact-1"],
        "gaps": ["confirm years of experience"],
    }


def test_from_dict_round_trips() -> None:
    dimension = _dimension()
    assert DimensionScore.from_dict(dimension.to_dict()) == dimension


def test_from_dict_rejects_a_missing_key() -> None:
    with pytest.raises(PermanentError):
        DimensionScore.from_dict({"dimension": DIMENSION_CV_MATCH, "score": 4})


def test_from_dict_rejects_a_non_mapping() -> None:
    with pytest.raises(PermanentError):
        DimensionScore.from_dict([DIMENSION_CV_MATCH])  # type: ignore[arg-type]


def test_from_dict_rejects_an_invalid_tier() -> None:
    with pytest.raises(PermanentError):
        DimensionScore.from_dict(
            {
                "dimension": DIMENSION_CV_MATCH,
                "score": 4,
                "evidence_tier": "certain",
                "evidence": [],
                "gaps": [],
            }
        )


def test_from_dict_rejects_an_out_of_range_score() -> None:
    with pytest.raises(PermanentError):
        DimensionScore.from_dict(
            {
                "dimension": DIMENSION_CV_MATCH,
                "score": 9,
                "evidence_tier": "supported",
                "evidence": [],
                "gaps": [],
            }
        )
