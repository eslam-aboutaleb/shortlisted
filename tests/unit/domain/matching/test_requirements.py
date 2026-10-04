"""Experience-requirements extraction (spec §7).

A deterministic parser turns the common requirement
phrasings a posting uses into the structured
`JobRequirements` value object, so fit scoring can
compare a candidate against what a posting actually
demands instead of keyword-guessing.

The rule that matters most (spec §7): **a missing
*preferred* requirement is a gap, never a hard
failure.** Only required deficiencies veto a posting.
"""

from __future__ import annotations

import pytest

from app.domain.common.errors import PermanentError
from app.domain.matching.requirements import JobRequirements, parse_requirements

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# Parsing: years
# ---------------------------------------------------------------------------


def test_plus_years_phrasing() -> None:
    reqs = parse_requirements("5+ years Python required")
    assert reqs.required_years == 5
    assert reqs.required_tech == ("python",)


def test_at_least_years_phrasing() -> None:
    reqs = parse_requirements("at least 5 years of experience")
    assert reqs.required_years == 5


def test_year_range_takes_the_floor() -> None:
    reqs = parse_requirements("3-5 years of experience")
    assert reqs.required_years == 3


def test_year_range_with_to() -> None:
    reqs = parse_requirements("3 to 5 years of experience")
    assert reqs.required_years == 3


def test_preferred_years() -> None:
    reqs = parse_requirements("2+ years preferred")
    assert reqs.preferred_years == 2
    assert reqs.required_years == 0


def test_highest_required_floor_wins() -> None:
    reqs = parse_requirements("3 years of experience\n5+ years Python required")
    assert reqs.required_years == 5


# ---------------------------------------------------------------------------
# Parsing: technology
# ---------------------------------------------------------------------------


def test_required_technology() -> None:
    reqs = parse_requirements("Python required")
    assert reqs.required_tech == ("python",)
    assert reqs.preferred_tech == ()


def test_preferred_technology() -> None:
    reqs = parse_requirements("Kubernetes preferred")
    assert reqs.preferred_tech == ("kubernetes",)
    assert reqs.required_tech == ()


def test_multiple_required_technologies() -> None:
    reqs = parse_requirements("Docker and Kubernetes required")
    assert reqs.required_tech == ("docker", "kubernetes")


def test_technology_with_experience_framing() -> None:
    reqs = parse_requirements("Experience with AWS and Terraform required")
    assert reqs.required_tech == ("aws", "terraform")


def test_must_have_phrasing() -> None:
    reqs = parse_requirements("must have 5 years of Python experience")
    assert reqs.required_years == 5
    assert reqs.required_tech == ("python",)


def test_multiline_requirements_merge() -> None:
    reqs = parse_requirements(
        "5+ years Python required\nKubernetes preferred\nDocker and Terraform required"
    )
    assert reqs.required_years == 5
    assert reqs.required_tech == ("docker", "python", "terraform")
    assert reqs.preferred_tech == ("kubernetes",)


# ---------------------------------------------------------------------------
# Parsing: leadership / management
# ---------------------------------------------------------------------------


def test_leadership_required() -> None:
    reqs = parse_requirements("leadership experience required")
    assert reqs.leadership_required is True


def test_management_required() -> None:
    reqs = parse_requirements("people management experience required")
    assert reqs.management_required is True


def test_leadership_not_required_by_default() -> None:
    reqs = parse_requirements("5+ years Python required")
    assert reqs.leadership_required is False
    assert reqs.management_required is False


# ---------------------------------------------------------------------------
# Defaults and edge cases
# ---------------------------------------------------------------------------


def test_empty_text_yields_empty_requirements() -> None:
    assert parse_requirements("") == JobRequirements()


def test_role_words_are_not_technologies() -> None:
    reqs = parse_requirements("10+ years of backend development experience")
    assert "development" not in reqs.required_tech


def test_negative_years_are_rejected() -> None:
    with pytest.raises(PermanentError):
        JobRequirements(required_years=-1)


# ---------------------------------------------------------------------------
# Evaluation (spec §7): preferred is never a hard failure
# ---------------------------------------------------------------------------


def test_missing_preferred_requirement_is_not_a_hard_failure() -> None:
    reqs = parse_requirements("Python required\nKubernetes preferred")
    evaluation = reqs.evaluate(years=5, technologies=["python"])
    assert evaluation.hard_failures == ()
    assert evaluation.gaps == ("missing preferred technology: kubernetes",)


def test_missing_required_technology_is_a_hard_failure() -> None:
    reqs = parse_requirements("Python required")
    evaluation = reqs.evaluate(years=5, technologies=["java"])
    assert "missing required technology: python" in evaluation.hard_failures


def test_years_shortfall_is_a_hard_failure() -> None:
    reqs = parse_requirements("5+ years of experience required")
    evaluation = reqs.evaluate(years=2, technologies=["python"])
    assert any("shortfall" in failure for failure in evaluation.hard_failures)


def test_missing_leadership_is_a_hard_failure() -> None:
    reqs = parse_requirements("leadership experience required")
    evaluation = reqs.evaluate(years=5, technologies=["python"])
    assert any("leadership" in failure for failure in evaluation.hard_failures)


def test_missing_management_is_a_hard_failure() -> None:
    reqs = parse_requirements("management experience required")
    evaluation = reqs.evaluate(years=5, technologies=["python"])
    assert any("management" in failure for failure in evaluation.hard_failures)


def test_satisfied_requirements_have_no_failures_or_gaps() -> None:
    reqs = parse_requirements("Python required\nKubernetes preferred")
    evaluation = reqs.evaluate(years=5, technologies=["python", "kubernetes"])
    assert evaluation.hard_failures == ()
    assert evaluation.gaps == ()


def test_technology_matching_is_case_insensitive() -> None:
    reqs = parse_requirements("Python required")
    evaluation = reqs.evaluate(years=1, technologies=["PYTHON"])
    assert evaluation.hard_failures == ()
