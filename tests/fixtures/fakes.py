"""Shared fakes for the tests that need no network and no database.

Modelled on the `tests/fakes.py` pattern in feder-cr/Jobs_Applier_AI_Agent
(AIHawk): one home for the doubles every suite reuses, so a port change is
edited once instead of in every test file that grew its own copy.

Keep a fake here only when at least two suites share its shape; a double
that encodes one test's intent belongs in that test's file.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from app.domain.ports import JobQuery, RawJob


class FakeJobSource:
    """A job source returning a fixed payload and recording what it was asked.

    Covers the discovery-path shape five suites used to define locally:
    ``search`` returns the jobs it was given and records the query;
    ``get_job`` is outside the discovery path, so it raises unless the
    fake was told to allow it (the discovery worker's fetch step).
    """

    name = "fake"

    def __init__(
        self,
        jobs: Sequence[RawJob] | None = None,
        *,
        configured: bool = True,
        allow_get_job: bool = False,
        supports_application: bool = False,
    ) -> None:
        self._jobs = list(jobs or [])
        self._configured = configured
        self._allow_get_job = allow_get_job
        self._supports_application = supports_application
        self.search_calls: list[JobQuery] = []
        self.fetched: list[str] = []

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return self._configured

    async def search(self, query: JobQuery) -> list[RawJob]:
        self.search_calls.append(query)
        return list(self._jobs)

    async def get_job(self, job_url: str) -> RawJob:
        self.fetched.append(job_url)
        if not self._allow_get_job:
            raise AssertionError("get_job is not part of the discovery path")
        return self._jobs[0]

    async def supports_application(self) -> bool:
        return self._supports_application

    async def close(self) -> None:
        return None
