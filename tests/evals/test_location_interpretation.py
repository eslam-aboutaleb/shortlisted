"""Location interpretation: the location and remote-scope matcher.

Three rules carry the behaviour, and the third is the one a
reasonable-looking implementation gets wrong. A REMOTE posting with
worldwide markers reaches everyone. A REMOTE posting that *names a
geography* is remote only within that geography, and does not
satisfy a GLOBAL-only preference - "remote" is a working
arrangement, not a location. And an UNKNOWN remote type never
satisfies a location constraint, because an unverifiable constraint
must not silently pass (spec §67).
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.application.job.filters import LocationFilter
from app.domain.job.job import RemoteType
from tests.evals.support import (
    MIN_EXAMPLES,
    EvalExample,
    load_dataset,
    remote_scope,
    synthetic_job,
)

pytestmark = [pytest.mark.eval, pytest.mark.eval_offline]

BEHAVIOUR = "location_interpretation"
dataset = load_dataset(BEHAVIOUR)
loaded_behaviour = dataset.behaviour


def _outcome(example: EvalExample) -> dict[str, object]:
    data = example.input
    # The matcher reads only `location` and `remote_type`, so the
    # rest of the posting is irrelevant to this behaviour.
    job = replace(
        synthetic_job(job_id=f"job-{example.id}"),
        location=tuple(data["job_location"]),
        remote_type=RemoteType(str(data["remote_type"])),
    )
    matcher = LocationFilter(
        tuple(data["candidate_locations"]),
        remote_scope(str(data["remote_scope"])),
    )
    satisfied = matcher.is_satisfied_by(job)
    return {
        "satisfied": satisfied,
        "reason": None if satisfied else matcher.reason,
    }


@pytest.mark.parametrize(
    "example",
    dataset.examples,
    ids=[example.id for example in dataset.examples],
)
def test_the_location_matches_the_dataset(example: EvalExample) -> None:
    example.assert_outcome(_outcome(example))


@pytest.mark.parametrize(
    "example",
    [item for item in dataset.examples if item.acceptable_outputs[0]["satisfied"]],
    ids=[
        item.id for item in dataset.examples if item.acceptable_outputs[0]["satisfied"]
    ],
)
def test_a_kept_posting_carries_no_rejection_reason(example: EvalExample) -> None:
    """A survivor and a rejection are different states, not one nullable flag."""
    outcome = _outcome(example)
    assert outcome["satisfied"] is True
    assert outcome["reason"] is None


def test_the_dataset_is_loaded_and_big_enough_to_be_a_suite() -> None:
    assert len(dataset.examples) >= MIN_EXAMPLES
    outcomes = {
        example.acceptable_outputs[0]["satisfied"] for example in dataset.examples
    }
    assert outcomes == {True, False}, "the dataset must pin both outcomes"
    remote_types = {example.input["remote_type"] for example in dataset.examples}
    assert "UNKNOWN" in remote_types, "the conservative unknown case must be pinned"
