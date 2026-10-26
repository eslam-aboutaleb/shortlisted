"""Explicit domain <-> ORM mappers for the job aggregate.

Domain value objects are deliberately *not* mapped
automatically (`models.py` docstring): a domain change
must not silently alter a column. These functions are
the only place a `Job` becomes a row and back, so a
schema drift shows up here as a type error rather than
as a silent data loss.

The `JobRecord` persistence DTO carries the
classification fields (`remote_type`, `employment_type`,
`salary_period`) as their string values, exactly as the
`jobs` table stores them. Converting between those
strings and the domain enums happens here, with an
`UNKNOWN` fallback so an unrecognized value from a
source adapter or a legacy row surfaces as unknown,
never as a crash (spec §12).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from app.domain.common.ids import CandidateId, JobId
from app.domain.common.money import Money, MoneyLike, SalaryPeriod
from app.domain.common.text_norm import JobStatus, Seniority
from app.domain.job.job import (
    EmploymentType,
    Job,
    RemoteType,
    enum_or_unknown,
)
from app.domain.job.salary import SalaryInfo, SalaryState
from app.domain.ports import JobRecord
from app.infrastructure.db.models import Job as JobModel


def job_to_record(
    job: Job,
    *,
    candidate_id: CandidateId,
    discovered_at: datetime,
    status: JobStatus = JobStatus.DISCOVERED,
) -> JobRecord:
    """A domain job as a persistence record.

    `candidate_id` and `discovered_at` are persistence
    concerns (tenancy and audit) that the domain entity
    deliberately does not carry, so the caller supplies
    them from its tenant context and injected clock.
    """
    original = job.salary.original if job.salary is not None else None
    return JobRecord(
        id=job.id,
        candidate_id=candidate_id,
        fingerprint=job.fingerprint,
        source=job.source,
        external_id=job.source_job_id,
        url=job.job_url,
        title=job.title,
        company=job.company,
        company_normalized=job.company_normalized,
        discovered_at=discovered_at,
        description_text=job.description,
        location=job.location,
        remote_type=job.remote_type.value,
        employment_type=job.employment_type.value,
        seniority=job.seniority,
        salary=job.salary,
        salary_min=original.min if original is not None else None,
        salary_max=original.max if original is not None else None,
        salary_currency=original.currency if original is not None else None,
        salary_period=(
            original.period.value if original is not None else SalaryPeriod.UNKNOWN.value
        ),
        status=status,
        posted_at=job.posted_at,
        requirements=job.requirements,
        preferred_requirements=job.preferred_requirements,
        skills=job.skills,
        deadline=job.deadline,
        apply_url=job.apply_url,
        easy_apply=job.easy_apply,
        raw_source_data=job.raw_source_data,
    )


def record_to_job(record: JobRecord) -> Job:
    """A persistence record as a domain job."""
    return Job(
        id=record.id,
        source=record.source,
        source_job_id=record.external_id,
        title=record.title,
        company=record.company,
        company_normalized=record.company_normalized,
        location=record.location,
        remote_type=enum_or_unknown(RemoteType, record.remote_type),
        employment_type=enum_or_unknown(EmploymentType, record.employment_type),
        seniority=enum_or_unknown(Seniority, record.seniority),
        description=record.description_text,
        requirements=record.requirements,
        preferred_requirements=record.preferred_requirements,
        skills=record.skills,
        salary=record.salary,
        posted_at=record.posted_at,
        deadline=record.deadline,
        job_url=record.url,
        apply_url=record.apply_url,
        easy_apply=record.easy_apply,
        raw_source_data=record.raw_source_data,
        fingerprint=record.fingerprint,
    )


def record_to_model(record: JobRecord) -> JobModel:
    """A persistence record as a row.

    The full salary value object is stored in `salary_data`
    so a round trip loses nothing; `salary_min`/`salary_max`/
    `salary_currency`/`salary_period`/`salary_state`/
    `salary_raw` are the queryable projection of
    `salary.original`, kept as columns so hard salary
    filters never need to deserialize JSON.
    """
    row = JobModel(
        id=uuid.UUID(str(record.id)),
        candidate_id=str(record.candidate_id),
        fingerprint=record.fingerprint,
        discovered_at=record.discovered_at,
    )
    apply_record_to_model(row, record)
    return row


def apply_record_to_model(row: JobModel, record: JobRecord) -> None:
    """Overwrite a row's mutable columns from a record.

    The upsert path reuses this so an insert and an update
    cannot drift apart: identity (`id`, `candidate_id`,
    `fingerprint`) and `discovered_at` are the row's anchor
    and are never rewritten here. A re-discovered posting
    therefore keeps the id it was first stored under, which
    is the id every analysis of it is keyed by; rewriting
    the primary key instead would orphan those rows and
    break the `job_matches` foreign key. The insert path
    sets the id once, from the record, in `record_to_model`.
    """
    salary = record.salary
    original = salary.original if salary is not None else None
    row.source = record.source
    row.external_id = record.external_id
    row.url = record.url
    row.apply_url = record.apply_url
    row.easy_apply = record.easy_apply
    row.title = record.title
    row.company = record.company
    row.company_normalized = record.company_normalized
    row.description_text = record.description_text
    row.locations = list(record.location)
    row.remote_type = record.remote_type
    row.seniority = record.seniority.value
    row.employment_type = record.employment_type
    row.salary_min = _money_amount(record.salary_min)
    row.salary_max = _money_amount(record.salary_max)
    row.salary_currency = record.salary_currency
    row.salary_period = record.salary_period
    row.salary_kind = record.salary_kind
    row.salary_state = (
        salary.state.value if salary is not None else SalaryState.SALARY_UNKNOWN.value
    )
    row.salary_raw = original.raw_text if original is not None else None
    row.salary_data = salary.to_dict() if salary is not None else None
    row.tags = list(record.tags)
    row.requirements = list(record.requirements)
    row.preferred_requirements = list(record.preferred_requirements)
    row.skills = list(record.skills)
    row.status = record.status.value
    row.posted_at = record.posted_at
    row.deadline = record.deadline
    row.raw_source_data = dict(record.raw_source_data)


def model_to_record(row: JobModel) -> JobRecord:
    """A row as a persistence record."""
    return JobRecord(
        id=JobId(str(row.id)),
        candidate_id=CandidateId(row.candidate_id),
        fingerprint=row.fingerprint,
        source=row.source,
        external_id=row.external_id,
        url=row.url,
        apply_url=row.apply_url,
        easy_apply=row.easy_apply,
        title=row.title,
        company=row.company,
        company_normalized=row.company_normalized,
        discovered_at=_require_datetime(row.discovered_at),
        description_text=row.description_text or "",
        location=tuple(row.locations or ()),
        remote_type=row.remote_type or "UNKNOWN",
        employment_type=row.employment_type or "UNKNOWN",
        seniority=enum_or_unknown(Seniority, row.seniority),
        salary=_salary_from_row(row),
        salary_min=_money_like(row.salary_min, row.salary_currency),
        salary_max=_money_like(row.salary_max, row.salary_currency),
        salary_currency=row.salary_currency,
        salary_period=row.salary_period or "UNKNOWN",
        salary_kind=row.salary_kind or "UNKNOWN",
        status=JobStatus(row.status) if row.status else JobStatus.DISCOVERED,
        posted_at=row.posted_at,
        tags=tuple(row.tags or ()),
        requirements=tuple(row.requirements or ()),
        preferred_requirements=tuple(row.preferred_requirements or ()),
        skills=tuple(row.skills or ()),
        deadline=row.deadline,
        raw_source_data=dict(row.raw_source_data or {}),
    )


def _money_amount(value: MoneyLike | None) -> Decimal | None:
    """The numeric amount of a `Money`, or `None`."""
    if isinstance(value, Money):
        return value.amount
    return None


def _money_like(amount: Decimal | None, currency: str | None) -> Money | None:
    """Rebuild a `Money` from its column projection.

    Both parts must be present: an amount without a
    currency is not a money value, so it stays unknown
    rather than being guessed.
    """
    if amount is None or not currency:
        return None
    return Money.of(amount, currency)


def _require_datetime(value: datetime | None) -> datetime:
    """The row's `discovered_at`, which the schema requires."""
    if value is None:
        raise ValueError("job row is missing discovered_at")
    return value


__all__ = [
    "apply_record_to_model",
    "job_to_record",
    "model_to_record",
    "record_to_job",
    "record_to_model",
]


def _salary_from_row(row: JobModel) -> SalaryInfo | None:
    """Legacy explicit columns remain evidence; never infer absent bounds or FX."""
    if row.salary_data is not None:
        return SalaryInfo.from_dict(row.salary_data)
    if row.salary_state != "SALARY_KNOWN" or not row.salary_currency:
        return None
    from app.domain.common.errors import PermanentError
    from app.domain.common.money import Money, SalaryPeriod
    from app.domain.job.salary_parser import ParsedSalary

    try:
        if row.salary_min is None and row.salary_max is None:
            return None
        return SalaryInfo.from_parsed(
            ParsedSalary(
                min=Money.of(row.salary_min, row.salary_currency)
                if row.salary_min is not None
                else None,
                max=Money.of(row.salary_max, row.salary_currency)
                if row.salary_max is not None
                else None,
                currency=row.salary_currency,
                period=SalaryPeriod(row.salary_period),
                raw_text=row.salary_raw or "",
            )
        )
    except (PermanentError, ValueError):
        return None
