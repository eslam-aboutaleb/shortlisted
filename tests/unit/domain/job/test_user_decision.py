"""A decision is validated, and one company is one key however it is written."""

from __future__ import annotations

import pytest

from app.domain.common.errors import PermanentError
from app.domain.job.user_decision import build_decision, subject_key

pytestmark = pytest.mark.unit


def test_a_company_is_matched_on_its_canonical_key() -> None:
    assert subject_key("exclude_company", "Acme, Inc.") == subject_key("exclude_company", "ACME")
    assert subject_key("exclude_company", "Acme") != subject_key("exclude_company", "Beta")


def test_a_posting_is_matched_on_its_trimmed_lowercase_id() -> None:
    assert subject_key("skip", "  ABC-1 ") == "abc-1"


def test_a_decision_trims_its_subject_and_turns_a_blank_reason_into_none() -> None:
    decision = build_decision("skip", "  job   42 ", "   ")
    assert (decision.kind, decision.subject, decision.reason) == ("skip", "job 42", None)
    assert build_decision("approve", "j1", " fits well ").reason == "fits well"


@pytest.mark.parametrize(
    ("kind", "subject", "reason"),
    [
        ("maybe", "j1", None),
        ("skip", "   ", None),
        ("skip", "x" * 201, None),
        ("skip", "j1", "y" * 501),
    ],
)
def test_a_bad_decision_is_refused(kind: str, subject: str, reason: str | None) -> None:
    with pytest.raises(PermanentError):
        build_decision(kind, subject, reason)


def test_a_decision_serializes_for_the_wire() -> None:
    assert build_decision("exclude_company", "Acme").to_dict() == {
        "kind": "exclude_company",
        "subject": "Acme",
        "reason": None,
        "decided_at": None,
    }
