from __future__ import annotations

from app.application.job.search_results import only_remote_open
from app.domain.common.ids import JobId
from app.domain.job.job import Job, RemoteType


def job(job_id: str, remote: RemoteType, *places: str) -> Job:
    return Job(
        id=JobId(job_id),
        source="ashby",
        source_job_id=job_id,
        title="Python Engineer",
        company="Acme",
        company_normalized="acme",
        location=places,
        remote_type=remote,
    )


def test_onsite_and_country_locked_jobs_do_not_use_up_the_inspection_places() -> None:
    keep = job("a", RemoteType.REMOTE, "Remote", "Global")
    jobs = (
        job("b", RemoteType.ONSITE, "Munich"),
        keep,
        job("c", RemoteType.REMOTE, "Canada Only"),
        job("d", RemoteType.UNKNOWN),
    )

    kept = only_remote_open(jobs)

    assert [j.id for j in kept] == [keep.id, JobId("d")]
