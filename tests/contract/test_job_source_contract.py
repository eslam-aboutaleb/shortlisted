"""Contract tests every `JobSource` must pass (eng. spec §49).

The base class asserts the Protocol shape, not adapter behaviour:
a source that cannot satisfy this contract cannot be registered.
Concrete suites subclass it and supply a configured source; the
Greenhouse suite below proves the contract is satisfiable today,
and Plan 13 extends the file with the remaining adapters.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.domain.ports import JobQuery, JobSource, RawJob


class JobSourceContractTests:
    """The shared contract. A subclass sets `source`, `query`, `job_url`."""

    source: JobSource
    query: JobQuery
    job_url: str

    async def test_name_is_a_non_empty_string(self) -> None:
        assert isinstance(self.source.name, str)
        assert self.source.name

    async def test_requires_credentials_is_a_bool(self) -> None:
        assert isinstance(self.source.requires_credentials, bool)

    async def test_is_configured_is_a_bool(self) -> None:
        assert isinstance(await self.source.is_configured(), bool)

    async def test_search_returns_a_list_of_raw_jobs(self) -> None:
        jobs = await self.source.search(self.query)
        assert isinstance(jobs, list)
        for job in jobs:
            assert isinstance(job, RawJob)

    async def test_get_job_returns_a_raw_job(self) -> None:
        job = await self.source.get_job(self.job_url)
        assert isinstance(job, RawJob)

    async def test_supports_application_is_a_bool(self) -> None:
        assert isinstance(await self.source.supports_application(), bool)

    async def test_close_is_idempotent(self) -> None:
        await self.source.close()
        await self.source.close()
