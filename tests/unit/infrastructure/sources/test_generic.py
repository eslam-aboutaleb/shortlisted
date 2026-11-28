"""The generic career-page source: a user-pasted URL."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from urllib.parse import urlparse

import httpx
import pytest

from app.domain.common.errors import BlockedError, PermanentError, TransientError
from app.domain.ports import JobQuery
from app.infrastructure.sources.generic import GenericSource

pytestmark = pytest.mark.unit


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
    assert job.title == "Frontend Developer"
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


# --- egress ------------------------------------------------------------------
#
# The candidate pasted the URL, so there is no allow-list to consult the way a
# browser navigation has. What is refused is the network this application
# itself lives in, and what makes that interesting is the redirect: a redirect
# is a server-side instruction, so a posting that points at the cloud metadata
# address or at the local database is refused before it is fetched.


def _recording_source(
    pages: dict[str, Callable[[httpx.Request], httpx.Response]],
) -> tuple[GenericSource, list[str]]:
    """A source whose handler answers by host, recording every ask.

    Each host has a page, so a test can show both that a blocked target would
    have been answerable and that it was never asked for.
    """
    visited: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        visited.append(str(request.url))
        return pages[request.url.host](request)

    return (
        GenericSource(client=httpx.AsyncClient(transport=httpx.MockTransport(handler))),
        visited,
    )


def _posting(host: str) -> dict[str, Callable[[httpx.Request], httpx.Response]]:
    """One host that always serves the JSON-LD posting."""
    return {host: lambda _request: httpx.Response(200, text=_JSON_LD_PAGE)}


def _redirect(location: str) -> dict[str, Callable[[httpx.Request], httpx.Response]]:
    """One host that redirects, and the target it redirects to."""
    target = urlparse(location)
    return {
        "acme.example": lambda _request: httpx.Response(302, headers={"location": location}),
        target.hostname or "": lambda _request: httpx.Response(200, text=_PLAIN_PAGE),
    }


async def test_a_job_page_is_still_fetched() -> None:
    source, visited = _recording_source(_posting("acme.example"))

    job = await source.get_job("https://acme.example/jobs/data-engineer")

    assert job.title == "Data Engineer"
    assert visited == ["https://acme.example/jobs/data-engineer"]


async def test_a_redirect_to_the_cloud_metadata_address_is_refused() -> None:
    source, visited = _recording_source(_redirect("http://169.254.169.254/latest/meta-data/"))

    with pytest.raises(BlockedError) as refused:
        await source.get_job("https://acme.example/jobs/1")

    assert refused.value.rule == "egress_link_local"
    assert visited == ["https://acme.example/jobs/1"], "the metadata host was never fetched"


async def test_a_redirect_to_the_local_database_port_is_refused() -> None:
    source, visited = _recording_source(_redirect("http://127.0.0.1:5433/"))

    with pytest.raises(BlockedError) as refused:
        await source.get_job("https://acme.example/jobs/1")

    assert refused.value.rule == "egress_loopback"
    assert visited == ["https://acme.example/jobs/1"]


async def test_a_redirect_to_loopback_by_name_is_refused() -> None:
    source, visited = _recording_source(_redirect("https://localhost:5173/admin"))

    with pytest.raises(BlockedError) as refused:
        await source.get_job("https://acme.example/jobs/1")

    assert refused.value.rule == "egress_loopback"
    assert visited == ["https://acme.example/jobs/1"]


async def test_a_redirect_into_private_address_space_is_refused() -> None:
    source, visited = _recording_source(_redirect("http://10.1.2.3/jobs/1"))

    with pytest.raises(BlockedError) as refused:
        await source.get_job("https://acme.example/jobs/1")

    assert refused.value.rule == "egress_private"
    assert visited == ["https://acme.example/jobs/1"]


async def test_a_metadata_url_is_refused_even_though_it_is_public() -> None:
    source = _source(httpx.MockTransport(lambda request: httpx.Response(200, text=_PLAIN_PAGE)))

    with pytest.raises(BlockedError) as refused:
        await source.get_job("https://169.254.169.254/latest/meta-data/")

    assert refused.value.rule == "egress_link_local"


async def test_a_relative_redirect_stays_on_the_host_that_sent_it() -> None:
    def redirecting_posting(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/jobs/1":
            return httpx.Response(302, headers={"location": "/jobs/2"})
        return httpx.Response(200, text=_JSON_LD_PAGE)

    source, visited = _recording_source({"acme.example": redirecting_posting})

    job = await source.get_job("https://acme.example/jobs/1")

    assert job.title == "Data Engineer"
    assert visited == ["https://acme.example/jobs/1", "https://acme.example/jobs/2"]


async def test_a_redirect_chain_that_never_lands_is_refused() -> None:
    source, visited = _recording_source(
        {"acme.example": lambda _request: httpx.Response(302, headers={"location": "/next"})}
    )

    with pytest.raises(PermanentError, match="redirected"):
        await source.get_job("https://acme.example/jobs/1")

    assert len(visited) == 6, "the chain is followed at most five times"


async def test_a_client_that_follows_redirects_itself_is_still_policed() -> None:
    """Defence-in-depth: an injected client with `follow_redirects=True` has
    already followed the hop, but the page is not accepted either."""

    def metadata_redirect(request: httpx.Request) -> httpx.Response:
        if request.url.host == "acme.example":
            return httpx.Response(302, headers={"location": "http://169.254.169.254/"})
        return httpx.Response(200, text=_PLAIN_PAGE)

    source = GenericSource(
        client=httpx.AsyncClient(transport=httpx.MockTransport(metadata_redirect))
    )

    with pytest.raises(BlockedError):
        await source.get_job("https://acme.example/jobs/1")


async def test_a_url_with_no_host_is_rejected() -> None:
    source = _source(httpx.MockTransport(lambda request: httpx.Response(200, text="")))

    with pytest.raises(PermanentError):
        await source.get_job("https://")


def test_a_greenhouse_page_title_is_split_into_job_and_company() -> None:
    from app.infrastructure.sources.generic import _job_from_page

    html = (
        "<html><head><title>Job Application for Applied AI Engineer at DistantJob</title>"
        "</head></html>"
    )
    raw = _job_from_page(html, "https://job-boards.greenhouse.io/distantjob/jobs/8941192002")
    assert raw.title == "Applied AI Engineer"
    assert raw.company_raw == "DistantJob"


def test_the_board_slug_names_the_company_when_the_page_does_not() -> None:
    from app.infrastructure.sources.generic import _job_from_page

    html = "<html><head><title>Backend Engineer</title></head></html>"
    raw = _job_from_page(html, "https://job-boards.greenhouse.io/acme-corp/jobs/1")
    assert (raw.title, raw.company_raw) == ("Backend Engineer", "Acme Corp")
    other = _job_from_page(html, "https://careers.example.com/jobs/1")
    assert other.company_raw == ""


def test_og_title_wins_over_the_page_title() -> None:
    from app.infrastructure.sources.generic import _job_from_page

    html = (
        "<head><title>Careers</title>"
        '<meta property="og:title" content="Data Scientist at Globex"></head>'
    )
    raw = _job_from_page(html, "https://careers.example.com/jobs/2")
    assert (raw.title, raw.company_raw) == ("Data Scientist", "Globex")
