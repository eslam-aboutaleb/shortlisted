"""Role-family matching: resume selection by family overlap.

The strategy scores each resume label against the job description by
per-family keyword counts and picks the highest dot product, with no
randomness anywhere. That determinism is the property under test:
re-running an application must never send a different CV.

The dataset pins the three outcomes that matter - the backend
family wins, the frontend family wins, and relative overlap beats
input order - plus the case where the description names no family at
all, where the first resume wins by default. Pinning that last one
matters: a future tie-break change should be a deliberate decision,
not something a regression suite silently blessed.
"""

from __future__ import annotations

import pytest

from app.domain.resume.selection import RoleFamilyStrategy
from tests.evals.support import (
    MIN_EXAMPLES,
    EvalExample,
    load_dataset,
    synthetic_resumes,
)

pytestmark = [pytest.mark.eval, pytest.mark.eval_offline]

BEHAVIOUR = "role_family_matching"
dataset = load_dataset(BEHAVIOUR)
loaded_behaviour = dataset.behaviour


async def _outcome(example: EvalExample) -> dict[str, object]:
    data = example.input
    selected = await RoleFamilyStrategy().select(
        str(data["job_description"]),
        synthetic_resumes(tuple(data["resume_labels"])),
    )
    return {"selected_label": None if selected is None else selected.label}


@pytest.mark.parametrize(
    "example",
    dataset.examples,
    ids=[example.id for example in dataset.examples],
)
async def test_the_selection_matches_the_dataset(example: EvalExample) -> None:
    example.assert_outcome(await _outcome(example))


@pytest.mark.parametrize(
    "example",
    dataset.examples,
    ids=[example.id for example in dataset.examples],
)
async def test_selection_is_reproducible(example: EvalExample) -> None:
    """Re-running an application must never send a different CV."""
    first = await _outcome(example)
    second = await _outcome(example)
    assert first == second, f"{example.id}: selection is not deterministic"


def test_the_dataset_is_loaded_and_big_enough_to_be_a_suite() -> None:
    assert len(dataset.examples) >= MIN_EXAMPLES
    selected = {
        example.acceptable_outputs[0]["selected_label"] for example in dataset.examples
    }
    assert len(selected) > 1, "the dataset must pin more than one selection"
