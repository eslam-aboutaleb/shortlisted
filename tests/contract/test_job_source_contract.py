"""Contract tests every `JobSource` must pass (eng. spec §49).

The base class asserts the Protocol shape, not adapter behaviour:
a source that cannot satisfy this contract cannot be registered.
Concrete suites subclass it and supply a configured source; the
Greenhouse and generic suites prove the contract is satisfiable
today against the real adapters, with the HTTP layer served by
`httpx.MockTransport` so the suite needs no network and no Docker.

The generic source is the one deliberate variation: it has no
search endpoint (a pasted page is one URL, not a corpus), so its
`search` contract is that it refuses with a classified
`PermanentError` rather than returning an empty list that would
look like "no jobs found".
"""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from app.domain.common.errors import PermanentError
from app.domain.ports import JobQuery, JobSource, RawJob
from app.infrastructure.sources.generic import GenericSource
from app.infrastructure.sources.greenhouse import GreenhouseSource
from app.infrastructure.sources.lever import LeverSource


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

    async def test_the_port_is_runtime_checkable(self) -> None:
        assert isinstance(self.source, JobSource)


# ---------------------------------------------------------------------------
# Greenhouse
# ---------------------------------------------------------------------------


BOARD_TOKEN = "acme"

_GREENHOUSE_LISTING = {
    "content": [
        {
            "id": 123456,
            "title": "Senior Engineer",
            "location": {"name": "Remote"},
            "created_at": "2026-01-15T10:30:00Z",
            "absolute_url": f"https://boards.greenhouse.io/{BOARD_TOKEN}/jobs/123456",
            "tags": ["python", "backend"],
        },
        {
            "id": 789012,
            "title": "Product Designer",
            "location": {"name": "Berlin"},
            "created_at": "2026-02-01T08:00:00Z",
            "absolute_url": f"https://boards.greenhouse.io/{BOARD_TOKEN}/jobs/789012",
            "tags": [],
        },
    ],
    "page": 1,
    "total": 2,
    "total_pages": 1,
}

_GREENHOUSE_DETAILED = {
    "id": 123456,
    "title": "Senior Engineer",
    "content": "<p>Build the platform. Requires Python and Kubernetes.</p>",
    "location": {"name": "Remote"},
    "created_at": "2026-01-15T10:30:00Z",
    "tags": ["python", "backend"],
}


def _greenhouse_handler(request: httpx.Request) -> httpx.Response:
    """Serve the two public boards endpoints the adapter calls."""
    if request.url.path.endswith("/jobs"):
        return httpx.Response(200, json=_GREENHOUSE_LISTING)
    if "/jobs/" in request.url.path:
        return httpx.Response(200, json=_GREENHOUSE_DETAILED)
    return httpx.Response(404, json={})


class _JumpingClock:
    """A clock that jumps forward, so rate limiting never delays."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        self.now += 100.0
        return self.now


class _NoSleep:
    async def __call__(self, seconds: float) -> None:
        return None


def _greenhouse_source() -> GreenhouseSource:
    return GreenhouseSource(
        BOARD_TOKEN,
        company="Acme",
        client=httpx.AsyncClient(transport=httpx.MockTransport(_greenhouse_handler)),
        rate_limit_per_host_rps=0,
        clock=_JumpingClock(),
        sleeper=_NoSleep(),
    )


class TestGreenhouseSourceSatisfiesTheContract(JobSourceContractTests):
    """The public boards adapter, against a mocked API."""

    source = _greenhouse_source()
    query = JobQuery(keywords=("engineer",))
    job_url = f"https://boards.greenhouse.io/{BOARD_TOKEN}/jobs/123456"

    async def test_search_maps_the_board_listing(self) -> None:
        jobs = await self.source.search(self.query)
        assert len(jobs) == 2
        assert jobs[0].source == "greenhouse"
        assert jobs[0].external_id == "123456"
        assert jobs[0].title == "Senior Engineer"
        assert jobs[0].location_raw == "Remote"
        assert jobs[0].remote is True
        assert jobs[0].posted_at == datetime(2026, 1, 15, 10, 30, tzinfo=UTC)

    async def test_get_job_returns_the_description(self) -> None:
        job = await self.source.get_job(self.job_url)
        assert job.description_html == (
            "<p>Build the platform. Requires Python and Kubernetes.</p>"
        )
        assert job.company_raw == "Acme"

    async def test_a_malformed_board_payload_is_a_permanent_error(self) -> None:
        source = GreenhouseSource(
            BOARD_TOKEN,
            company="Acme",
            client=httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda request: httpx.Response(200, json={"unexpected": True})
                )
            ),
            rate_limit_per_host_rps=0,
        )
        with pytest.raises(PermanentError, match="content is not a list"):
            await source.search(self.query)

    async def test_one_kind_with_one_identity_per_board(self) -> None:
        """N boards are N registrations of one kind, and the kind is the domain's.

        `identity` is what the registry keys a registration on, so
        two boards are two sources; `name` — and the `RawJob.source`
        it stamps on every posting — stays the kind, because that is
        the field dedup, persistence and the API read.
        """
        second = GreenhouseSource(
            "beta",
            company="Beta",
            client=httpx.AsyncClient(
                transport=httpx.MockTransport(_greenhouse_handler)
            ),
            rate_limit_per_host_rps=0,
        )

        assert self.source.identity == BOARD_TOKEN
        assert second.identity == "beta"
        assert self.source.name == second.name == "greenhouse"

        jobs = await second.search(self.query)

        assert [job.source for job in jobs] == ["greenhouse", "greenhouse"]


# ---------------------------------------------------------------------------
# Generic
# ---------------------------------------------------------------------------


_GENERIC_JOB_PAGE = """\
<!doctype html>
<html>
<head><title>Data Engineer at Acme</title></head>
<body>
<script type="application/ld+json">
{
  "@type": "JobPosting",
  "title": "Data Engineer",
  "description": "<p>Build the data platform.</p>",
  "hiringOrganization": {"name": "Acme"},
  "jobLocation": {
    "@type": "Place",
    "address": {"addressLocality": "Cairo", "addressCountry": "Egypt"}
  },
  "datePosted": "2026-02-10",
  "employmentType": "FULL_TIME",
  "skills": ["Python", "SQL"]
}
</script>
</body>
</html>
"""


def _generic_handler(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, text=_GENERIC_JOB_PAGE)


class TestGenericSourceSatisfiesTheContract(JobSourceContractTests):
    """The pasted-URL fallback, against a mocked page."""

    source = GenericSource(
        client=httpx.AsyncClient(transport=httpx.MockTransport(_generic_handler))
    )
    query = JobQuery(keywords=("data",))
    job_url = "https://acme.example/jobs/data-engineer"

    async def test_search_returns_a_list_of_raw_jobs(self) -> None:
        """A generic page is one URL, not a corpus: `search` refuses.

        This is the one deliberate variation on the base contract. An
        empty list would read as "no jobs found"; a classified
        `PermanentError` reads as "this source cannot search", which is
        what a pasted page is.
        """
        with pytest.raises(PermanentError, match="no search endpoint"):
            await self.source.search(self.query)

    async def test_get_job_extracts_the_json_ld_posting(self) -> None:
        job = await self.source.get_job(self.job_url)
        assert job.source == "generic"
        assert job.title == "Data Engineer"
        assert job.company_raw == "Acme"
        assert job.location_raw == "Cairo, Egypt"
        assert job.employment_type == "FULL_TIME"
        assert job.tags == ("Python", "SQL")

    async def test_get_job_preserves_the_raw_html(self) -> None:
        job = await self.source.get_job(self.job_url)
        assert job.raw["html"] == _GENERIC_JOB_PAGE

    async def test_a_non_http_url_is_rejected(self) -> None:
        with pytest.raises(PermanentError, match="only http"):
            await self.source.get_job("javascript:alert(1)")

    async def test_an_adapter_with_no_identity_still_satisfies_the_port(self) -> None:
        """Identity is optional: the port declares `name` and nothing more.

        A source that describes no board of its own registers exactly
        as it did before per-board identity existed — the registry
        reads an identity only where a source offers one.
        """
        assert getattr(self.source, "identity", "") == ""
        assert isinstance(self.source, JobSource)


# ---------------------------------------------------------------------------
# Lever
# ---------------------------------------------------------------------------


_LEVER_LISTING = [
    {
        "id": "abc-123",
        "text": "Senior Engineer",
        "hostedUrl": f"https://jobs.lever.co/{BOARD_TOKEN}/abc-123",
        "descriptionHtml": "<p>Build the platform. Requires Python.</p>",
        "categories": {"location": "Remote", "team": "Engineering"},
        "postedAt": "2026-01-15T10:30:00Z",
    },
    {
        "id": "789012",
        "text": "Product Designer",
        "hostedUrl": f"https://jobs.lever.co/{BOARD_TOKEN}/789012",
        "descriptionHtml": "<p>Design the product.</p>",
        "categories": {"location": "Berlin"},
        "postedAt": "2026-02-01T08:00:00Z",
    },
]


def _lever_handler(request: httpx.Request) -> httpx.Response:
    """Serve the two public postings endpoints the adapter calls."""
    segments = [segment for segment in request.url.path.split("/") if segment]
    if len(segments) == 3:  # v0/postings/{company}
        return httpx.Response(200, json=_LEVER_LISTING)
    posting_id = segments[-1]
    for posting in _LEVER_LISTING:
        if posting["id"] == posting_id:
            return httpx.Response(200, json=posting)
    return httpx.Response(404, json={})


class TestLeverSourceSatisfiesTheContract(JobSourceContractTests):
    """The public postings adapter, against a mocked API."""

    source = LeverSource(
        BOARD_TOKEN,
        client=httpx.AsyncClient(transport=httpx.MockTransport(_lever_handler)),
        rate_limit_per_host_rps=0,
        clock=_JumpingClock(),
        sleeper=_NoSleep(),
    )
    query = JobQuery(keywords=("engineer",))
    job_url = f"https://jobs.lever.co/{BOARD_TOKEN}/abc-123"

    async def test_search_maps_the_board_listing(self) -> None:
        jobs = await self.source.search(self.query)
        assert len(jobs) == 2
        assert jobs[0].source == "lever"
        assert jobs[0].external_id == "abc-123"
        assert jobs[0].title == "Senior Engineer"
        assert jobs[0].location_raw == "Remote"
        assert jobs[0].remote is True
        assert jobs[0].posted_at == datetime(2026, 1, 15, 10, 30, tzinfo=UTC)

    async def test_get_job_returns_the_description(self) -> None:
        job = await self.source.get_job(self.job_url)
        assert job.description_html == "<p>Build the platform. Requires Python.</p>"
        assert job.company_raw == BOARD_TOKEN
