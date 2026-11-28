"""`import_job_by_url` through the real dispatcher, handler and database.

The network edge is the only thing replaced: `_source_for_url` hands back a
Workable source over `httpx.MockTransport` serving the two payload shapes the
live Gramian account returns. Normalisation, the refusal rule and the store
are the real ones.
"""

from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from app.application.capabilities.external import ExternalDispatcher
from app.domain.common.ids import CandidateId
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.sources.workable import WorkableSource
from app.interfaces.api.routers import mcp_facade
from app.interfaces.api.routers.mcp_facade import _import_handlers, get_uow

pytestmark = pytest.mark.integration

_DESCRIPTION = (
    "<p>We are seeking a Machine Learning Research and Engineering Specialist for an "
    "advanced AI training project covering model development, training and inference "
    "systems, numerical computing and performance optimisation. This is a coding-intensive "
    "role requiring hands-on Python and machine learning engineering.</p>"
)
_DETAIL = {
    "shortcode": "3630C28B2A",
    "title": "Machine Learning Research & Engineering Specialist",
    "remote": True,
    "workplace": "remote",
    "type": "contract",
    "published": "2026-10-26T00:00:00.000Z",
    "locations": [{"city": "", "country": "Egypt", "countryCode": "EG", "hidden": False}],
    "description": _DESCRIPTION,
    "requirements": "<ul><li>Strong Python programming skills required.</li></ul>",
    "benefits": "",
}
_URL = "https://apply.workable.com/gramian/j/3630C28B2A"


def _transport(detail: dict) -> httpx.MockTransport:
    return httpx.MockTransport(lambda request: httpx.Response(200, json=detail))


async def _call(settings, monkeypatch, args, *, detail):
    engine = build_engine(settings)
    owner = CandidateId(str(uuid4()))

    def factory():
        return SqlAlchemyUnitOfWork(engine=engine)

    monkeypatch.setattr(
        mcp_facade,
        "_source_for_url",
        lambda url: WorkableSource(
            "",
            client=httpx.AsyncClient(transport=_transport(detail)),
            rate_limit_per_host_rps=1000,
        ),
    )
    request = SimpleNamespace(
        app=SimpleNamespace(dependency_overrides={get_uow: factory}, state=SimpleNamespace()),
    )
    dispatcher = ExternalDispatcher(
        granted_scopes=lambda: ["discovery:write"],
        handlers=_import_handlers(request=request, principal=SimpleNamespace(candidate_id=owner)),  # type: ignore[arg-type]
    )
    return await dispatcher.call("import_job_by_url", args), factory, owner


async def test_a_pasted_link_becomes_a_stored_job_and_importing_twice_keeps_one(
    settings, monkeypatch
):
    result, factory, owner = await _call(settings, monkeypatch, {"url": _URL}, detail=_DETAIL)

    assert result["status"] == "succeeded", result
    data = result["data"]
    assert data["job"]["title"] == "Machine Learning Research & Engineering Specialist"
    assert data["source"] == "workable"
    assert data["submitted"] is False
    assert data["stated_requirements"] >= 1
    async with factory() as uow:
        stored = await uow.repositories.jobs.get(data["job"]["id"], candidate_id=owner)
    assert stored is not None
    assert "Strong Python" in " ".join(stored.requirements)
    assert stored.apply_url == _URL

    again = await _call_with(factory, owner, monkeypatch)
    assert again["data"]["job"]["id"] == data["job"]["id"]


async def _call_with(factory, owner, monkeypatch):
    monkeypatch.setattr(
        mcp_facade,
        "_source_for_url",
        lambda url: WorkableSource(
            "",
            client=httpx.AsyncClient(transport=_transport(_DETAIL)),
            rate_limit_per_host_rps=1000,
        ),
    )
    request = SimpleNamespace(
        app=SimpleNamespace(dependency_overrides={get_uow: factory}, state=SimpleNamespace()),
    )
    dispatcher = ExternalDispatcher(
        granted_scopes=lambda: ["discovery:write"],
        handlers=_import_handlers(request=request, principal=SimpleNamespace(candidate_id=owner)),  # type: ignore[arg-type]
    )
    return await dispatcher.call("import_job_by_url", {"url": _URL})


async def test_a_page_with_no_description_is_refused_and_nothing_is_saved(settings, monkeypatch):
    stub = {**_DETAIL, "description": "", "requirements": "", "benefits": ""}

    result, factory, owner = await _call(settings, monkeypatch, {"url": _URL}, detail=stub)

    assert result["status"] == "failed"
    assert result["error"]["code"] == "invalid_arguments"
    assert "no readable job description" in result["error"]["message"]
    async with factory() as uow:
        page = await uow.repositories.jobs.list_for_candidate(candidate_id=owner)
    assert list(page.items) == []


async def test_only_https_links_are_accepted(settings, monkeypatch):
    result, _, _ = await _call(
        settings, monkeypatch, {"url": "http://apply.workable.com/j/3630C28B2A"}, detail=_DETAIL
    )

    assert result["status"] == "failed"
    assert "https" in result["error"]["message"]
