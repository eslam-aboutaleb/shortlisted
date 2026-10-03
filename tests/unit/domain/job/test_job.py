"""The normalized `Job` entity (spec §12).

The entity is the source-agnostic model every source adapter
normalizes into. It is a frozen value object: identity is the
`id` plus the `fingerprint`, and every collection is a tuple so
two jobs built from the same posting compare equal no matter
which source delivered them.
"""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.domain.common.ids import JobId
from app.domain.common.money import Money, SalaryPeriod
from app.domain.common.text_norm import Seniority
from app.domain.job.job import EmploymentType, Job, RemoteType
from app.domain.job.salary import (
    OriginalSalary,
    SalaryInfo,
    SalaryState,
)

pytestmark = pytest.mark.unit

NOW = datetime(2024, 6, 1, 12, 0, tzinfo=UTC)
DEADLINE = datetime(2024, 7, 15, 9, 30, tzinfo=UTC)


def _salary() -> SalaryInfo:
    return SalaryInfo(
        original=OriginalSalary(
            min=Money.of(Decimal("10000"), "EGP"),
            max=Money.of(Decimal("20000"), "EGP"),
            currency="EGP",
            period=SalaryPeriod.MONTH,
            raw_text="10000-20000 EGP/month",
        ),
        state=SalaryState.SALARY_KNOWN,
    )


def _job(**overrides: object) -> Job:
    fields: dict[str, object] = {
        "id": JobId("job-1"),
        "source": "test",
        "source_job_id": "ext-1",
        "title": "Senior Engineer",
        "company": "Acme Inc.",
        "company_normalized": "acme",
        "location": ("Cairo", "Egypt"),
        "remote_type": RemoteType.HYBRID,
        "employment_type": EmploymentType.FULL_TIME,
        "seniority": Seniority.SENIOR,
        "description": "Build distributed systems.",
        "requirements": ("python", "sql"),
        "preferred_requirements": ("docker",),
        "skills": ("python", "sql"),
        "salary": _salary(),
        "posted_at": NOW,
        "deadline": DEADLINE,
        "job_url": "https://acme.example/jobs/1",
        "apply_url": "https://acme.example/apply",
        "easy_apply": True,
        "raw_source_data": {"view_count": 42},
        "fingerprint": "fp-1",
    }
    fields.update(overrides)
    return Job(**fields)  # type: ignore[arg-type]


def test_construction_with_every_spec_field() -> None:
    job = _job()
    assert job.id == JobId("job-1")
    assert job.source == "test"
    assert job.source_job_id == "ext-1"
    assert job.title == "Senior Engineer"
    assert job.company == "Acme Inc."
    assert job.company_normalized == "acme"
    assert job.location == ("Cairo", "Egypt")
    assert job.remote_type is RemoteType.HYBRID
    assert job.employment_type is EmploymentType.FULL_TIME
    assert job.seniority is Seniority.SENIOR
    assert job.description == "Build distributed systems."
    assert job.requirements == ("python", "sql")
    assert job.preferred_requirements == ("docker",)
    assert job.skills == ("python", "sql")
    assert job.salary == _salary()
    assert job.posted_at == NOW
    assert job.deadline == DEADLINE
    assert job.job_url == "https://acme.example/jobs/1"
    assert job.apply_url == "https://acme.example/apply"
    assert job.easy_apply is True
    assert job.raw_source_data == {"view_count": 42}
    assert job.fingerprint == "fp-1"


def test_defaults_are_safe_sentinels() -> None:
    job = Job(
        id=JobId("job-2"),
        source="test",
        source_job_id="ext-2",
        title="Engineer",
        company="Acme",
        company_normalized="acme",
    )
    assert job.location == ()
    assert job.remote_type is RemoteType.UNKNOWN
    assert job.employment_type is EmploymentType.UNKNOWN
    assert job.seniority is Seniority.UNKNOWN
    assert job.description == ""
    assert job.requirements == ()
    assert job.preferred_requirements == ()
    assert job.skills == ()
    assert job.salary is None
    assert job.posted_at is None
    assert job.deadline is None
    assert job.job_url == ""
    assert job.apply_url is None
    assert job.easy_apply is None
    assert job.raw_source_data == {}
    assert job.fingerprint == ""


def test_remote_type_vocabulary() -> None:
    assert {r.value for r in RemoteType} == {"REMOTE", "HYBRID", "ONSITE", "UNKNOWN"}


def test_employment_type_vocabulary() -> None:
    assert {e.value for e in EmploymentType} == {
        "FULL_TIME",
        "PART_TIME",
        "CONTRACT",
        "TEMPORARY",
        "INTERNSHIP",
        "FREELANCE",
        "OTHER",
        "UNKNOWN",
    }


def test_is_frozen() -> None:
    job = _job()
    with pytest.raises(FrozenInstanceError):
        job.title = "changed"  # type: ignore[misc]


def test_list_inputs_are_coerced_to_tuples() -> None:
    job = _job(
        location=["Cairo", "Egypt"],
        requirements=["python"],
        preferred_requirements=["docker"],
        skills=["python"],
    )
    assert isinstance(job.location, tuple)
    assert isinstance(job.requirements, tuple)
    assert isinstance(job.preferred_requirements, tuple)
    assert isinstance(job.skills, tuple)
    assert job.location == ("Cairo", "Egypt")
    assert job.requirements == ("python",)


def test_equality_by_identity() -> None:
    assert _job() == _job()
    assert _job() != _job(id=JobId("other"))
    assert _job() != _job(fingerprint="other-fingerprint")
    assert _job() != _job(title="Other title")


def test_serialization_round_trip() -> None:
    job = _job()
    payload = job.to_dict()
    assert json.dumps(payload)
    assert Job.from_dict(payload) == job


def test_serialization_round_trip_without_optional_fields() -> None:
    job = Job(
        id=JobId("job-3"),
        source="test",
        source_job_id="ext-3",
        title="Engineer",
        company="Acme",
        company_normalized="acme",
    )
    assert Job.from_dict(job.to_dict()) == job


def test_from_dict_maps_unknown_enum_strings_to_unknown() -> None:
    payload = _job().to_dict()
    payload["remote_type"] = "WEIRD"
    payload["employment_type"] = "WEIRD"
    payload["seniority"] = "WEIRD"
    job = Job.from_dict(payload)
    assert job.remote_type is RemoteType.UNKNOWN
    assert job.employment_type is EmploymentType.UNKNOWN
    assert job.seniority is Seniority.UNKNOWN


def test_to_dict_is_json_safe() -> None:
    payload = _job().to_dict()
    assert payload["posted_at"] == NOW.isoformat()
    assert payload["deadline"] == DEADLINE.isoformat()
    assert payload["remote_type"] == "HYBRID"
    assert payload["salary"]["original"]["min"] == {
        "amount": "10000",
        "currency": "EGP",
    }
    assert isinstance(payload["salary"], dict)
