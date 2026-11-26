"""Salary interpretation: the free-text parser and the period projection.

The behaviour pinned here is the one that decides whether a posting
can be compared against the candidate's floor: what the posting
actually said, and what that projects onto. Two rules carry it. A
figure is only ever KNOWN when it was parsed out of the text - a
phrasing with no number is UNKNOWN, never zero (spec §8). And the
figures as stated are never overwritten by the projection, so a
reviewer can always see the original.

The hourly annualisation example is the arithmetic trap: 2080
working hours, not the 8760 of a calendar year.
"""

from __future__ import annotations

import pytest

from app.domain.common.money import SalaryPeriod
from app.domain.job.salary import SalaryInfo, SalaryState
from app.domain.job.salary_parser import parse_salary_detailed
from tests.evals.support import MIN_EXAMPLES, EvalExample, load_dataset

pytestmark = [pytest.mark.eval, pytest.mark.eval_offline]

BEHAVIOUR = "salary_interpretation"
dataset = load_dataset(BEHAVIOUR)
loaded_behaviour = dataset.behaviour

_UNKNOWN: dict[str, object] = {
    "state": "unknown",
    "currency": None,
    "period": None,
    "min": None,
    "max": None,
    "annual_min": None,
    "annual_max": None,
}


def _amount(money: object) -> str | None:
    return None if money is None else str(money.amount)  # type: ignore[attr-defined]


def _outcome(example: EvalExample) -> dict[str, object]:
    data = example.input
    result = parse_salary_detailed(
        str(data["text"]),
        default_currency=data["default_currency"],
        default_period=SalaryPeriod(str(data["default_period"])),
    )
    if result.salary is None:
        assert result.warnings, "an unparsable salary must say why"
        return dict(_UNKNOWN)
    info = SalaryInfo.from_parsed(result.salary)
    assert info.state is SalaryState.SALARY_KNOWN
    annual = info.normalized.annual
    return {
        "state": "known",
        "currency": info.original.currency,
        "period": info.original.period.value,
        "min": _amount(info.original.min),
        "max": _amount(info.original.max),
        "annual_min": _amount(None if annual is None else annual.min),
        "annual_max": _amount(None if annual is None else annual.max),
    }


@pytest.mark.parametrize(
    "example",
    dataset.examples,
    ids=[example.id for example in dataset.examples],
)
def test_the_parse_matches_the_dataset(example: EvalExample) -> None:
    example.assert_outcome(_outcome(example))


@pytest.mark.parametrize(
    "example",
    [
        item
        for item in dataset.examples
        if item.acceptable_outputs[0]["state"] == "unknown"
    ],
    ids=[
        item.id
        for item in dataset.examples
        if item.acceptable_outputs[0]["state"] == "unknown"
    ],
)
def test_an_unresolvable_salary_is_never_turned_into_a_number(
    example: EvalExample,
) -> None:
    """Spec §8: unknown, not zero. Zero passes every floor."""
    outcome = _outcome(example)
    assert outcome == _UNKNOWN
    assert outcome["min"] is None
    assert outcome["annual_min"] is None


def test_the_dataset_is_loaded_and_big_enough_to_be_a_suite() -> None:
    assert len(dataset.examples) >= MIN_EXAMPLES
    states = {
        output["state"]
        for example in dataset.examples
        for output in example.acceptable_outputs
    }
    assert states == {"known", "unknown"}, "the dataset must pin both salary states"
