"""Seniority interpretation: title detection and the floor comparison.

Two behaviours, pinned together because the second consumes the
first. Detection is conservative on purpose: a title that states no
band is UNKNOWN, and UNKNOWN never satisfies a floor, because a
posting the system could not classify must not pass a hard filter
on a guess (spec §67).

The UNKNOWN example is therefore the load-bearing one, and the
clear-the-floor examples are what stop it from being satisfied by a
comparator that always returns false.
"""

from __future__ import annotations

import pytest

from app.domain.common.text_norm import DEFAULT_NORMALIZER, Seniority
from tests.evals.support import MIN_EXAMPLES, EvalExample, load_dataset

pytestmark = [pytest.mark.eval, pytest.mark.eval_offline]

BEHAVIOUR = "seniority_interpretation"
dataset = load_dataset(BEHAVIOUR)
loaded_behaviour = dataset.behaviour


#: The examples where the title states no band at all. UNKNOWN
#: must never clear a floor, which is the conservative rule this
#: suite pins.
_UNKNOWN_EXAMPLES = tuple(
    item
    for item in dataset.examples
    if item.acceptable_outputs[0]["seniority"] == "UNKNOWN"
)


def _outcome(example: EvalExample) -> dict[str, object]:
    data = example.input
    level = DEFAULT_NORMALIZER.detect_seniority(str(data["text"]))
    floor = data["floor"]
    return {
        "seniority": level.value,
        "at_least_floor": None
        if floor is None
        else level.at_least(Seniority(str(floor))),
    }


@pytest.mark.parametrize(
    "example",
    dataset.examples,
    ids=[example.id for example in dataset.examples],
)
def test_the_seniority_matches_the_dataset(example: EvalExample) -> None:
    example.assert_outcome(_outcome(example))


@pytest.mark.parametrize(
    "example",
    _UNKNOWN_EXAMPLES,
    ids=[item.id for item in _UNKNOWN_EXAMPLES],
)
def test_an_unclassifiable_title_never_clears_a_floor(example: EvalExample) -> None:
    """The conservative rule, asserted independently of the dataset."""
    outcome = _outcome(example)
    assert outcome["seniority"] == "UNKNOWN"
    assert outcome["at_least_floor"] is False
    for floor in ("INTERN", "JUNIOR", "MID", "SENIOR", "STAFF", "DIRECTOR"):
        assert Seniority.UNKNOWN.at_least(Seniority(floor)) is False, floor


def test_the_dataset_is_loaded_and_big_enough_to_be_a_suite() -> None:
    assert len(dataset.examples) >= MIN_EXAMPLES
    floors = {example.input["floor"] for example in dataset.examples}
    assert floors >= {"SENIOR", "JUNIOR"}, (
        "the dataset must exercise the floor comparison"
    )
