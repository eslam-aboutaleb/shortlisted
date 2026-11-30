"""Recruitee, Breezy, Personio and SmartRecruiters adapters read real feed shapes.

The payloads are trimmed copies of what the live feeds returned on 2026-11-29
(hostaway.recruitee.com, almentor.breezy.hr, personio.jobs.personio.de,
api.smartrecruiters.com/DeliveryHero). The HTTP client is real; only the
network is a transport.
"""

from __future__ import annotations

import httpx
import pytest

from app.domain.common.errors import PermanentError, TransientError
from app.domain.ports import JobQuery
from app.infrastructure.sources.small_boards import (
    BreezySource,
    PersonioSource,
    RecruiteeSource,
    SmartRecruitersSource,
)

pytestmark = pytest.mark.unit
QUERY = JobQuery(keywords=())


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


RECRUITEE = {
    "offers": [
        {
            "id": 2837171,
            "title": "Director of Technical Support",
            "status": "published",
            "careers_url": "https://careers.hostaway.com/o/director",
            "description": "<p>Fully remote</p>",
            "requirements": "<ul><li>8+ years</li></ul>",
            "city": "Manila",
            "country": "Philippines",
            "remote": True,
            "on_site": False,
            "company_name": "Hostaway",
            "published_at": "2026-11-24 12:11:45 UTC",
            "employment_type_code": "fulltime_permanent",
            "department": "Technical Support",
        },
        {"id": 2, "title": "Draft role", "status": "draft", "careers_url": "https://x.example/o/d"},
        {"id": 3, "title": "No link", "status": "published", "careers_url": "http://x.example"},
    ]
}


async def test_recruitee_maps_published_offers_only() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=RECRUITEE)

    async with _client(handler) as client:
        jobs = await RecruiteeSource("hostaway", client=client).search(QUERY)
    assert seen == ["https://hostaway.recruitee.com/api/offers/"]
    (job,) = jobs
    assert (job.title, job.company_raw, job.remote) == (
        "Director of Technical Support",
        "Hostaway",
        True,
    )
    assert job.location_raw == "Manila, Philippines"
    assert "8+ years" in job.description_html
    assert job.posted_at is not None and job.posted_at.year == 2026


async def test_recruitee_rejects_unexpected_shape_and_bad_slug() -> None:
    async with _client(lambda r: httpx.Response(200, json={"error": "x"})) as client:
        with pytest.raises(PermanentError):
            await RecruiteeSource("hostaway", client=client).search(QUERY)
    with pytest.raises(PermanentError):
        RecruiteeSource("evil.example.com/x")


BREEZY = [
    {
        "id": "617fd04c8a6b",
        "name": "Business Development Specialist",
        "url": "https://almentor.breezy.hr/p/617fd04c8a6b-bd",
        "published_date": "2026-10-25T09:12:04.610Z",
        "type": {"id": "fullTime", "name": "Full-Time"},
        "department": "Enterprise",
        "company": {"name": "almentor"},
        "location": {
            "country": {"name": "Egypt", "id": "EG"},
            "city": "Cairo",
            "is_remote": True,
            "remote_details": {"value": "hybrid", "label": "Hybrid"},
        },
    },
    {
        "id": "b",
        "name": "Remote Engineer",
        "url": "https://almentor.breezy.hr/p/b",
        "location": {
            "country": {"name": "Egypt"},
            "is_remote": True,
            "remote_details": {"value": "fully"},
        },
    },
]


async def test_breezy_hybrid_is_not_remote_and_full_remote_is() -> None:
    async with _client(lambda r: httpx.Response(200, json=BREEZY)) as client:
        hybrid, remote = await BreezySource("almentor", client=client).search(QUERY)
    assert hybrid.remote is None and hybrid.location_raw == "Cairo, Egypt"
    assert remote.remote is True
    assert hybrid.description_html == ""


async def test_breezy_missing_portal_page_is_not_a_job_list() -> None:
    async with _client(
        lambda r: httpx.Response(200, text="<html>Career portal not found</html>")
    ) as client:
        with pytest.raises(PermanentError):
            await BreezySource("maxab", client=client).search(QUERY)


PERSONIO = """<?xml version="1.0" encoding="UTF-8"?>
<workzag-jobs>
<position><id>11</id><subcompany>Acme GmbH</subcompany><office>Munich</office>
<department>Tech</department><name>Python Engineer</name>
<jobDescriptions><jobDescription><name>Tasks</name>
<value>&lt;p&gt;Build APIs&lt;/p&gt;</value></jobDescription></jobDescriptions>
<employmentType>permanent</employmentType><createdAt>2026-11-26T16:55:38+00:00</createdAt></position>
<position><id></id><name>No id</name></position>
</workzag-jobs>"""


async def test_personio_reads_positions_and_sections() -> None:
    async with _client(lambda r: httpx.Response(200, text=PERSONIO)) as client:
        (job,) = await PersonioSource("acme", client=client).search(QUERY)
    assert job.url == "https://acme.jobs.personio.de/job/11"
    assert job.company_raw == "Acme GmbH" and job.location_raw == "Munich"
    assert "Build APIs" in job.description_html and "Tasks" in job.description_html


async def test_personio_wrong_document_and_errors() -> None:
    async with _client(lambda r: httpx.Response(200, text="<html></html>")) as client:
        with pytest.raises(PermanentError):
            await PersonioSource("acme", client=client).search(QUERY)
    async with _client(lambda r: httpx.Response(200, text="not xml")) as client:
        with pytest.raises(PermanentError):
            await PersonioSource("acme", client=client).search(QUERY)
    async with _client(lambda r: httpx.Response(404)) as client:
        with pytest.raises(PermanentError):
            await PersonioSource("acme", client=client).search(QUERY)
    async with _client(lambda r: httpx.Response(429)) as client:
        with pytest.raises(TransientError):
            await PersonioSource("acme", client=client).search(QUERY)


def _sr_item(identifier: str, *, remote: bool) -> dict:
    return {
        "id": identifier,
        "name": f"Role {identifier}",
        "company": {"name": "Delivery Hero"},
        "releasedDate": "2026-11-29T08:52:36.475Z",
        "typeOfEmployment": {"label": "Full-time"},
        "location": {"country": "eg", "remote": remote, "fullLocation": "Maadi, , Egypt"},
    }


async def test_smartrecruiters_pages_and_fetches_detail_only_for_remote() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/postings/2"):
            return httpx.Response(
                200,
                json={
                    "postingUrl": "https://jobs.smartrecruiters.com/DeliveryHero/2-role",
                    "jobAd": {"sections": {"jobDescription": {"text": "<p>Python</p>"}}},
                },
            )
        offset = int(request.url.params["offset"])
        content = [_sr_item("1", remote=False), _sr_item("2", remote=True)] if offset == 0 else []
        return httpx.Response(200, json={"totalFound": 2, "content": content})

    async with _client(handler) as client:
        jobs = await SmartRecruitersSource("DeliveryHero", client=client).search(QUERY)
    onsite, remote = jobs
    assert onsite.description_html == "" and onsite.remote is None
    assert remote.description_html == "<p>Python</p>" and remote.remote is True
    assert remote.url.endswith("/2-role")
    assert onsite.url == "https://jobs.smartrecruiters.com/DeliveryHero/1"
    assert not any(path.endswith("/postings/1") for path in calls)


async def test_smartrecruiters_survives_one_failed_detail_and_rejects_bad_ids() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/postings/2"):
            return httpx.Response(500)
        return httpx.Response(200, json={"totalFound": 1, "content": [_sr_item("2", remote=True)]})

    async with _client(handler) as client:
        (job,) = await SmartRecruitersSource("X", client=client).search(QUERY)
    assert job.description_html == ""
    with pytest.raises(PermanentError):
        SmartRecruitersSource("a/../b")
    async with _client(lambda r: httpx.Response(200, json={"nope": 1})) as client:
        with pytest.raises(PermanentError):
            await SmartRecruitersSource("X", client=client).search(QUERY)


async def test_get_job_matches_by_url_or_fails() -> None:
    async with _client(lambda r: httpx.Response(200, json=RECRUITEE)) as client:
        source = RecruiteeSource("hostaway", client=client)
        job = await source.get_job("https://careers.hostaway.com/o/director")
        assert job.external_id == "2837171"
        with pytest.raises(PermanentError):
            await source.get_job("https://careers.hostaway.com/o/other")
