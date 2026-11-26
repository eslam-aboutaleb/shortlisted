"""Domain <-> persistence mappers for the `Job` aggregate (spec §12).

The mapper is the only place a `Job` becomes a row and
back, so a schema drift shows up here as a type error
rather than as silent data loss. Raw classification
strings from the persistence layer must map onto the
domain enums with an `UNKNOWN` fallback, never a crash.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.domain.common.ids import CandidateId, JobId
from app.domain.common.money import Money, SalaryPeriod
from app.domain.common.text_norm import Seniority
from app.domain.job.job import EmploymentType, Job, RemoteType
from app.domain.job.salary import (
    OriginalSalary,
    SalaryInfo,
    SalaryState,
)
from app.domain.ports import JobRecord, JobStatus
from app.infrastructure.db.mappers.job import (
    apply_record_to_model,
    job_to_record,
    model_to_record,
    record_to_job,
    record_to_model,
)

pytestmark = pytest.mark.unit

CANDIDATE = CandidateId("local-candidate")
JOB_ID = JobId("3f2a1b0c-0000-4000-8000-000000000001")
NOW = datetime(2024, 6, 1, 12, 0, tzinfo=UTC)
DISCOVERED = datetime(2024, 6, 2, 9, 0, tzinfo=UTC)
DEADLINE = datetime(2024, 8, 1, 9, 0, tzinfo=UTC)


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


def _job() -> Job:
    return Job(
        id=JOB_ID,
        source="indeed",
        source_job_id="ext-77",
        title="Senior Engineer",
        company="Acme Inc.",
        company_normalized="acme",
        location=("Cairo", "Egypt"),
        remote_type=RemoteType.HYBRID,
        employment_type=EmploymentType.FULL_TIME,
        seniority=Seniority.SENIOR,
        description="Build distributed systems.",
        requirements=("python", "sql"),
        preferred_requirements=("docker",),
        skills=("python", "sql"),
        salary=_salary(),
        posted_at=NOW,
        deadline=DEADLINE,
        job_url="https://acme.example/jobs/77",
        apply_url="https://acme.example/apply",
        easy_apply=True,
        raw_source_data={"view_count": 42},
        fingerprint="fp-77",
    )


def test_job_to_record_to_job_round_trip() -> None:
    record = job_to_record(_job(), candidate_id=CANDIDATE, discovered_at=DISCOVERED)
    assert record.id == JOB_ID
    assert record.candidate_id == CANDIDATE
    assert record.fingerprint == "fp-77"
    assert record.source == "indeed"
    assert record.external_id == "ext-77"
    assert record.url == "https://acme.example/jobs/77"
    assert record.discovered_at == DISCOVERED
    assert record.status is JobStatus.DISCOVERED
    job = record_to_job(record)
    assert job == _job()


def test_round_trip_preserves_every_field() -> None:
    job = _job()
    record = job_to_record(job, candidate_id=CANDIDATE, discovered_at=DISCOVERED)
    round_tripped = record_to_job(record)
    assert round_tripped.id == job.id
    assert round_tripped.source == job.source
    assert round_tripped.source_job_id == job.source_job_id
    assert round_tripped.title == job.title
    assert round_tripped.company == job.company
    assert round_tripped.company_normalized == job.company_normalized
    assert round_tripped.location == job.location
    assert round_tripped.remote_type is job.remote_type
    assert round_tripped.employment_type is job.employment_type
    assert round_tripped.seniority is job.seniority
    assert round_tripped.description == job.description
    assert round_tripped.requirements == job.requirements
    assert round_tripped.preferred_requirements == job.preferred_requirements
    assert round_tripped.skills == job.skills
    assert round_tripped.salary == job.salary
    assert round_tripped.posted_at == job.posted_at
    assert round_tripped.deadline == job.deadline
    assert round_tripped.job_url == job.job_url
    assert round_tripped.apply_url == job.apply_url
    assert round_tripped.easy_apply == job.easy_apply
    assert round_tripped.raw_source_data == job.raw_source_data
    assert round_tripped.fingerprint == job.fingerprint


def test_record_carries_the_salary_projection() -> None:
    record = job_to_record(_job(), candidate_id=CANDIDATE, discovered_at=DISCOVERED)
    assert record.salary_min == Money.of(Decimal("10000"), "EGP")
    assert record.salary_max == Money.of(Decimal("20000"), "EGP")
    assert record.salary_currency == "EGP"
    assert record.salary_period == "MONTH"


def test_unknown_classification_strings_map_to_unknown() -> None:
    record = job_to_record(_job(), candidate_id=CANDIDATE, discovered_at=DISCOVERED)
    record = JobRecord(
        id=record.id,
        candidate_id=record.candidate_id,
        fingerprint=record.fingerprint,
        source=record.source,
        external_id=record.external_id,
        url=record.url,
        title=record.title,
        company=record.company,
        company_normalized=record.company_normalized,
        discovered_at=DISCOVERED,
        description_text=record.description_text,
        remote_type="WEIRD",
        employment_type="WEIRD",
        seniority="WEIRD",
    )
    job = record_to_job(record)
    assert job.remote_type is RemoteType.UNKNOWN
    assert job.employment_type is EmploymentType.UNKNOWN
    assert job.seniority is Seniority.UNKNOWN


def test_record_to_model_to_record_round_trip() -> None:
    record = job_to_record(_job(), candidate_id=CANDIDATE, discovered_at=DISCOVERED)
    model = record_to_model(record)
    assert model.id == uuid.UUID(str(JOB_ID))
    assert model.candidate_id == str(CANDIDATE)
    assert model.locations == ["Cairo", "Egypt"]
    assert model.remote_type == "HYBRID"
    assert model.employment_type == "FULL_TIME"
    assert model.requirements == ["python", "sql"]
    assert model.skills == ["python", "sql"]
    assert model.deadline == DEADLINE
    assert model.apply_url == "https://acme.example/apply"
    assert model.easy_apply is True
    assert model.raw_source_data == {"view_count": 42}
    assert model.salary_data is not None
    round_tripped = model_to_record(model)
    assert round_tripped == record


def test_model_unknown_classification_strings_map_to_unknown() -> None:
    record = job_to_record(_job(), candidate_id=CANDIDATE, discovered_at=DISCOVERED)
    model = record_to_model(record)
    model.remote_type = "WEIRD"
    model.employment_type = "WEIRD"
    model.seniority = "WEIRD"
    job = record_to_job(model_to_record(model))
    assert job.remote_type is RemoteType.UNKNOWN
    assert job.employment_type is EmploymentType.UNKNOWN
    assert job.seniority is Seniority.UNKNOWN


def test_record_to_model_derives_the_salary_columns() -> None:
    record = job_to_record(_job(), candidate_id=CANDIDATE, discovered_at=DISCOVERED)
    model = record_to_model(record)
    assert model.salary_min == Decimal("10000")
    assert model.salary_max == Decimal("20000")
    assert model.salary_currency == "EGP"
    assert model.salary_period == "MONTH"
    assert model.salary_state == "SALARY_KNOWN"
    assert model.salary_raw == "10000-20000 EGP/month"


def test_record_to_model_without_salary() -> None:
    job = _job()
    job = Job(
        id=job.id,
        source=job.source,
        source_job_id=job.source_job_id,
        title=job.title,
        company=job.company,
        company_normalized=job.company_normalized,
    )
    record = job_to_record(job, candidate_id=CANDIDATE, discovered_at=DISCOVERED)
    model = record_to_model(record)
    assert model.salary_data is None
    assert model.salary_min is None
    assert model.salary_max is None
    assert model.salary_currency is None
    assert model.salary_period == "UNKNOWN"
    assert model.salary_state == "SALARY_UNKNOWN"
    round_tripped = model_to_record(model)
    assert round_tripped.salary is None


def test_applying_a_record_leaves_the_row_identity_alone() -> None:
    """A re-discovered posting keeps the id its row was written with.

    The upsert path re-stamps only the mutable columns. Rewriting
    `id` would repoint every `job_matches` row that cites the old
    one and refuse the write, which is how a whole discovery
    cycle used to fail the moment it re-saw a posting it had
    already analysed.
    """
    first = record_to_model(
        job_to_record(_job(), candidate_id=CANDIDATE, discovered_at=DISCOVERED)
    )
    later = job_to_record(
        Job(
            id=JobId(str(uuid.uuid4())),
            source=_job().source,
            source_job_id=_job().source_job_id,
            title="Staff Engineer",
            company=_job().company,
            company_normalized=_job().company_normalized,
            fingerprint=_job().fingerprint,
        ),
        candidate_id=CANDIDATE,
        discovered_at=DISCOVERED,
    )
    apply_record_to_model(first, later)
    assert first.id == uuid.UUID(str(JOB_ID))
    assert first.title == "Staff Engineer"
    assert first.fingerprint == _job().fingerprint
