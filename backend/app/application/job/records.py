"""Pure conversion between domain postings and candidate-owned persistence DTOs."""

from datetime import datetime

from app.domain.common.ids import CandidateId
from app.domain.common.money import SalaryPeriod
from app.domain.common.text_norm import JobStatus, Seniority
from app.domain.job.job import EmploymentType, Job, RemoteType, enum_or_unknown
from app.domain.ports import JobRecord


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
