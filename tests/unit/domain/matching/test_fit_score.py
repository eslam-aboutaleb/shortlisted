"""The `FitScore` domain model (spec §15).

A frozen value object: the structured output of fit
analysis. The score is clamped to ``[0, 100]`` because
it is a percentage a caller computes from several
signals; confidence is bounded to ``[0, 1]`` because it
is a probability. Every collection is a tuple so two
analyses of the same posting compare equal no matter
which layer built them.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from typing import Any

import pytest

from app.domain.common.errors import PermanentError
from app.domain.matching.fit_score import FitScore

pytestmark = pytest.mark.unit


def _full_score(**overrides: Any) -> FitScore:
    """A fully-populated score, with per-test overrides."""
    fields: dict[str, Any] = {
        "fit_score": 72,
        "confidence": 0.81,
        "strengths": ("python", "backend"),
        "gaps": ("kubernetes",),
        "hard_failures": (),
        "required_match": 0.75,
        "preferred_match": 0.5,
        "explanations": ("7 of 9 required skills present",),
        "evidence_fact_ids": ("fact-1", "fact-2"),
    }
    fields.update(overrides)
    return FitScore(**fields)


# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------


def test_defaults_are_empty_and_zero() -> None:
    score = FitScore()
    assert score.fit_score == 0
    assert score.confidence == 0.0
    assert score.strengths == ()
    assert score.gaps == ()
    assert score.hard_failures == ()
    assert score.required_match == 0.0
    assert score.preferred_match == 0.0
    assert score.explanations == ()
    assert score.evidence_fact_ids == ()


def test_construction_carries_every_field() -> None:
    score = _full_score()
    assert score.fit_score == 72
    assert score.confidence == 0.81
    assert score.strengths == ("python", "backend")
    assert score.gaps == ("kubernetes",)
    assert score.hard_failures == ()
    assert score.required_match == 0.75
    assert score.preferred_match == 0.5
    assert score.explanations == ("7 of 9 required skills present",)
    assert score.evidence_fact_ids == ("fact-1", "fact-2")


def test_is_frozen() -> None:
    score = _full_score()
    with pytest.raises(FrozenInstanceError):
        score.fit_score = 99  # type: ignore[misc]


def test_lists_are_coerced_to_tuples() -> None:
    score = FitScore(strengths=["python"], gaps=["kubernetes"], hard_failures=["years"])
    assert score.strengths == ("python",)
    assert score.gaps == ("kubernetes",)
    assert score.hard_failures == ("years",)


def test_equality_is_value_based() -> None:
    assert _full_score() == _full_score()
    assert _full_score() != _full_score(fit_score=73)


# ---------------------------------------------------------------------------
# Clamping and bounds
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,clamped", [(-5, 0), (0, 0), (50, 50), (100, 100), (150, 100)]
)
def test_fit_score_is_clamped_to_0_100(raw: int, clamped: int) -> None:
    assert FitScore(fit_score=raw).fit_score == clamped


@pytest.mark.parametrize("confidence", [0.0, 0.5, 1.0])
def test_confidence_accepts_the_unit_interval(confidence: float) -> None:
    assert FitScore(confidence=confidence).confidence == confidence


@pytest.mark.parametrize("confidence", [-0.01, 1.5])
def test_confidence_outside_unit_interval_is_rejected(confidence: float) -> None:
    with pytest.raises(PermanentError) as excinfo:
        FitScore(confidence=confidence)
    assert "confidence" in str(excinfo.value)


@pytest.mark.parametrize("match", [0.0, 0.5, 1.0])
def test_match_ratios_accept_the_unit_interval(match: float) -> None:
    score = FitScore(required_match=match, preferred_match=match)
    assert score.required_match == match
    assert score.preferred_match == match


@pytest.mark.parametrize("match", [-0.1, 1.1])
def test_match_ratios_outside_unit_interval_are_rejected(match: float) -> None:
    with pytest.raises(PermanentError):
        FitScore(required_match=match)
    with pytest.raises(PermanentError):
        FitScore(preferred_match=match)


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------


def test_to_dict_is_json_safe() -> None:
    score = _full_score()
    data = score.to_dict()
    assert data["fit_score"] == 72
    assert data["confidence"] == 0.81
    assert data["strengths"] == ["python", "backend"]
    assert data["gaps"] == ["kubernetes"]
    assert data["hard_failures"] == []
    assert data["required_match"] == 0.75
    assert data["preferred_match"] == 0.5
    assert data["explanations"] == ["7 of 9 required skills present"]
    assert data["evidence_fact_ids"] == ["fact-1", "fact-2"]


def test_from_dict_round_trips() -> None:
    score = _full_score()
    assert FitScore.from_dict(score.to_dict()) == score


def test_from_dict_rejects_a_bad_shape() -> None:
    with pytest.raises(PermanentError):
        FitScore.from_dict({"fit_score": "not-an-int"})


def test_from_dict_rejects_a_non_mapping() -> None:
    with pytest.raises(PermanentError):
        FitScore.from_dict(["fit_score"])  # type: ignore[arg-type]
