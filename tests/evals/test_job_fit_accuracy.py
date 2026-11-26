"""Job-fit accuracy: the deterministic requirement evaluation.

`JobRequirements.evaluate` is the check every posting passes before
an embedding or a token is spent, so its reading of a posting is
the system's first chance to be wrong. The dataset pins that
reading: which missing technologies are hard failures and which are
gaps, how a year range contributes, and that leadership and
management are separate signals.
"""

from __future__ import annotations

import pytest

from app.domain.matching.requirements import parse_requirements
from tests.evals.support import MIN_EXAMPLES, EvalExample, load_dataset

pytestmark = [pytest.mark.eval, pytest.mark.eval_offline]

BEHAVIOUR = "job_fit_accuracy"
dataset = load_dataset(BEHAVIOUR)
loaded_behaviour = dataset.behaviour


def _outcome(example: EvalExample) -> dict[str, object]:
    data = example.input
    requirement_text = "\n".join(
        [*data["requirements"], *data["preferred_requirements"]]
    )
    evaluation = parse_requirements(requirement_text).evaluate(
        years=int(data["years"]),
        technologies=tuple(data["technologies"]),
        leadership=bool(data.get("leadership", False)),
        management=bool(data.get("management", False)),
    )
    return {
        "missing_required_tech": list(evaluation.missing_required_tech),
        "missing_preferred_tech": list(evaluation.missing_preferred_tech),
        "years_shortfall": evaluation.years_shortfall,
        "leadership_missing": evaluation.leadership_missing,
        "management_missing": evaluation.management_missing,
    }


@pytest.mark.parametrize(
    "example",
    dataset.examples,
    ids=[example.id for example in dataset.examples],
)
def test_the_requirement_evaluation_matches_the_dataset(example: EvalExample) -> None:
    example.assert_outcome(_outcome(example))


def test_the_dataset_is_loaded_and_big_enough_to_be_a_suite() -> None:
    assert len(dataset.examples) >= MIN_EXAMPLES
    assert all(example.acceptable_outputs for example in dataset.examples)
    assert all(example.forbidden_outputs for example in dataset.examples)


def test_a_missing_preference_is_never_a_hard_failure() -> None:
    """The rule the whole module exists to protect (spec §7)."""
    evaluation = parse_requirements("Python required\nKubernetes preferred").evaluate(
        years=6, technologies=("python",)
    )
    assert evaluation.missing_preferred_tech == ("kubernetes",)
    assert evaluation.missing_required_tech == ()
    assert evaluation.hard_failures == ()
    assert evaluation.gaps == ("missing preferred technology: kubernetes",)
