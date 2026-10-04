"""The generic career-page source: a user-pasted URL."""

from __future__ import annotations

from datetime import datetime

import httpx
import pytest

from app.domain.common.errors import PermanentError, TransientError
from app.domain.ports import JobQuery
from app.infrastructure.sources.generic import GenericSource

_JSON_LD_PAGE = """\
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
    "address": {
      "addressLocality": "Cairo",
      "addressCountry": "Egypt"
    }
  },
  "datePosted": "2026-02-10",
  "employmentType": "FULL_TIME",
  "skills": ["Python", "SQL"]
}
</script>
</body>
</html>
"""

_PLAIN_PAGE = """\
<!doctype html>
<html>
<head>
<title>Frontend Developer at Globex</title>
<meta property="og:site_name" content="Globex Careers" />
</head>
<body><h1>Frontend Developer</h1></body>
</html>
"""


def _source(handler: httpx.MockTransport) -> GenericSource:
    return GenericSource(client=httpx.AsyncClient(transport=handler))


async def test_get_job_extracts_the_json_ld_posting() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=_JSON_LD_PAGE)

    source = _source(httpx.MockTransport(handler))
    job = await source.get_job("https://acme.example/jobs/data-engineer")
    assert job.source == "generic"
    assert job.title == "Data Engineer"
    assert job.description_html == "<p>Build the data platform.</p>"
    assert job.company_raw == "Acme"
    assert job.location_raw == "Cairo, Egypt"
    # `datePosted` is date-only here, and `_datetime` parses that as a naive
    # datetime, so the assertion has to be naive to match the parser.
    assert job.posted_at == datetime(2026, 2, 10)  # noqa: DTZ001
    assert job.employment_type == "FULL_TIME"
    assert job.tags == ("Python", "SQL")


async def test_get_job_preserves_the_raw_html() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=_JSON_LD_PAGE)

    source = _source(httpx.MockTransport(handler))
    job = await source.get_job("https://acme.example/jobs/data-engineer")
    assert job.raw["html"] == _JSON_LD_PAGE


async def test_get_job_falls_back_to_title_and_og_tags() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=_PLAIN_PAGE)

    source = _source(httpx.MockTransport(handler))
    job = await source.get_job("https://globex.example/jobs/fe")
    assert job.title == "Frontend Developer at Globex"
    assert job.company_raw == "Globex Careers"
    assert job.description_html == _PLAIN_PAGE


async def test_a_non_http_url_is_rejected() -> None:
    source = _source(httpx.MockTransport(lambda request: httpx.Response(200, text="")))
    with pytest.raises(PermanentError):
        await source.get_job("javascript:alert(1)")


async def test_an_http_error_is_transient() -> None:
    source = _source(httpx.MockTransport(lambda request: httpx.Response(503)))
    with pytest.raises(TransientError):
        await source.get_job("https://acme.example/jobs/1")


async def test_a_client_error_is_permanent() -> None:
    source = _source(httpx.MockTransport(lambda request: httpx.Response(404)))
    with pytest.raises(PermanentError):
        await source.get_job("https://acme.example/jobs/1")


async def test_a_network_error_is_transient() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    source = _source(httpx.MockTransport(handler))
    with pytest.raises(TransientError):
        await source.get_job("https://acme.example/jobs/1")


async def test_search_is_not_supported() -> None:
    source = _source(httpx.MockTransport(lambda request: httpx.Response(200, text="")))
    with pytest.raises(PermanentError):
        await source.search(JobQuery(keywords=("x",)))


async def test_the_generic_source_is_always_configured() -> None:
    source = _source(httpx.MockTransport(lambda request: httpx.Response(200, text="")))
    assert await source.is_configured() is True
    assert source.requires_credentials is False
    assert await source.supports_application() is False
