"""Pinned residence classifications participate in the strict offline quality gate."""

from datetime import UTC, datetime

import pytest

from app.domain.job.remote_eligibility import assess_remote_eligibility

from .support import EvalExample, load_dataset

pytestmark = [pytest.mark.eval, pytest.mark.eval_offline]
BEHAVIOUR = "remote_eligibility"
dataset = load_dataset(BEHAVIOUR)
loaded_behaviour = dataset.behaviour


@pytest.mark.parametrize("example", dataset.examples, ids=lambda example: example.id)
def test_residence_evidence_matches_golden_case(example: EvalExample) -> None:
    evidence = assess_remote_eligibility(
        example.input["text"],
        candidate_country=example.input["country"],
        posting_url="https://example.test/job",
        observed_at=datetime(2026, 10, 27, tzinfo=UTC),
        source_name="offline-fixture",
        verified=True,
    )
    example.assert_outcome({"status": evidence.status.value})


@pytest.mark.parametrize("example", dataset.examples, ids=lambda example: example.id)
def test_incorrect_residence_classification_fails_the_gate(
    example: EvalExample,
) -> None:
    for forbidden in example.forbidden_outputs:
        with pytest.raises(AssertionError):
            example.assert_outcome(forbidden)
