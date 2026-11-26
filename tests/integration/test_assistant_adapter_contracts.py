"""Exercise assistant memory and diagnostic adapters with synthetic candidate data."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, Request
from tests.integration._persistent_uow import PersistentUnitOfWork

from app.domain.candidate.career import (
    CandidateProfile,
    CareerFact,
    EvidenceKind,
    EvidenceSpan,
    FactCategory,
    FactOrigin,
)
from app.domain.common.ids import CandidateId, FactId
from app.domain.job_search.preferences import SearchPreferences
from app.domain.ports import Principal
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.events.bus import InProcessEventBus
from app.infrastructure.sources.registry import SourceRegistry
from app.interfaces.api.routers import connections
from app.interfaces.api.routers.assistant_tools import AssistantTools
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.integration


@pytest.fixture
def adapters():
    app = FastAPI()
    app.state.event_bus = InProcessEventBus()
    app.include_router(connections.router, prefix="/api")
    owner = CandidateId("adapter-owner")
    shared = MemorySession()

    def factory():
        return PersistentUnitOfWork(shared)

    principal = Principal(candidate_id=owner, is_local=True)
    app.dependency_overrides[get_principal] = lambda: principal
    app.dependency_overrides[connections.get_uow] = factory
    request = Request({"type": "http", "app": app})
    return app, factory, AssistantTools(request, principal, factory)


async def test_search_reports_provider_failure_without_inventing_results(adapters):
    app, _, tools = adapters
    failed = SimpleNamespace(
        name="failed",
        is_configured=AsyncMock(return_value=True),
        search=AsyncMock(side_effect=RuntimeError("synthetic-private-token")),
    )
    empty = SimpleNamespace(
        name="empty",
        is_configured=AsyncMock(return_value=True),
        search=AsyncMock(return_value=[]),
    )
    disabled = SimpleNamespace(
        name="disabled", is_configured=AsyncMock(return_value=False), search=AsyncMock()
    )
    app.state.sources = SourceRegistry()
    for source in (failed, empty, disabled):
        source.requires_credentials = False
        app.state.sources.register_job_source(source)
    result = await tools.execute("search_jobs", {"query": "Python"})
    assert result["matches_found"] == 0 and result["jobs"] == []
    assert {error["source"] for error in result["errors"]} == {"failed"}
    assert "synthetic-private-token" not in str(result)
    assert failed.search.await_count and empty.search.await_count
    disabled.search.assert_not_awaited()
    with pytest.raises(ValueError, match="query"):
        await tools.execute("search_jobs", {"query": " "})


async def test_memory_only_exposes_owned_evidenced_facts_and_saved_preferences(
    adapters,
):
    app, factory, tools = adapters
    owner = tools.principal.candidate_id
    evidence = EvidenceSpan("synthetic-cv", EvidenceKind.CV_TEXT, 0, 6, "Python")
    fact = CareerFact(
        FactId("verified"), owner, FactCategory.SKILL, "Python", evidence=(evidence,)
    )
    preferences = replace(SearchPreferences.defaults(), included_roles=("Python",))
    async with factory() as uow:
        await uow.repositories.candidate_profiles.upsert(
            CandidateProfile(owner, "Fixture Candidate", "candidate@example.test")
        )
        await uow.repositories.career_facts.add_many(
            [
                fact,
                replace(fact, id=FactId("withheld"), allowed_for_application=False),
                replace(
                    fact, id=FactId("unevidenced"), origin=FactOrigin.USER, evidence=()
                ),
                replace(
                    fact, id=FactId("other-owner"), candidate_id=CandidateId("other")
                ),
            ]
        )
        await uow.repositories.settings.update(owner, preferences, 0)
        await uow.commit()
    memory = await tools.execute("query_answer_memory", {})
    assert memory["profile"]["email"] == "candidate@example.test"
    assert [f["id"] for f in memory["facts"]] == ["verified"]
    assert (await tools.execute("get_search_preferences", {})) == preferences.to_dict()
    other = AssistantTools(
        Request({"type": "http", "app": app}),
        Principal(candidate_id=CandidateId("stranger"), is_local=True),
        factory,
    )
    assert (await other.execute("query_answer_memory", {})) == {
        "status": "not_found",
        "profile": None,
        "facts": [],
    }
    assert (await other.execute("list_jobs", {}))["items"] == []
    with pytest.raises(ValueError, match="Unsupported tool"):
        await other.execute("submit_application", {})


@pytest.mark.parametrize(
    "payload",
    [
        {"credentials": {"token": "synthetic-secret"}},
        {"metadata": {"token": "synthetic-secret"}},
        {"scopes": ["send-mail"]},
    ],
)
async def test_public_configuration_cannot_store_credentials_or_grant_scopes(
    adapters, payload
):
    app, factory, tools = adapters
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        response = await client.post("/api/connections/models/configure", json=payload)
        assert response.status_code == 422
        assert "synthetic-secret" not in response.text
        async with factory() as uow:
            assert (
                await uow.repositories.tool_connections.list_all(
                    candidate_id=str(tools.principal.candidate_id)
                )
                == []
            )


@pytest.mark.parametrize("service", ["models", "search", "cv_parser", "browser"])
async def test_diagnostic_success_requires_an_actual_probe(adapters, service):
    app, _, _ = adapters
    reachable = AsyncMock(return_value=True)
    app.state.llm = SimpleNamespace(is_reachable=reachable)
    source = SimpleNamespace(
        name="fixture",
        is_configured=AsyncMock(return_value=True),
        search=AsyncMock(return_value=[]),
    )
    app.state.sources = SourceRegistry()
    app.state.sources.register_job_source(source)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        await client.post(
            f"/api/connections/{service}/configure", json={"enabled": True}
        )
        result = (await client.post(f"/api/connections/{service}/test")).json()
        assert result["success"] is True and result["status"] == "available", result
        stored = next(
            row
            for row in (await client.get("/api/connections")).json()
            if row["service_type"] == service
        )
        assert stored["last_tested_at"] and stored["error_message"] is None
        if service == "models":
            reachable.assert_awaited_once()
        if service == "search":
            assert source.search.await_count == 1
            assert source.search.await_args.args[0].limit == 1


@pytest.mark.parametrize(
    "reachable", [None, False, RuntimeError("synthetic-private-token")]
)
async def test_failed_model_probe_cannot_claim_a_connection_or_leak_secrets(
    adapters, reachable
):
    app, _, _ = adapters
    probe = AsyncMock(return_value=reachable)
    if isinstance(reachable, Exception):
        probe.side_effect = reachable
    app.state.llm = None if reachable is None else SimpleNamespace(is_reachable=probe)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        await client.post("/api/connections/models/configure", json={"enabled": True})
        response = await client.post("/api/connections/models/test")
        assert response.json()["success"] is False
        assert response.json()["status"] == "degraded"
        assert "synthetic-private-token" not in response.text


async def test_disconnection_during_probe_wins_over_late_success(adapters):
    app, _, _ = adapters
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:

        async def reachable():
            await client.post("/api/connections/models/disconnect")
            return True

        app.state.llm = SimpleNamespace(is_reachable=reachable)
        await client.post("/api/connections/models/configure", json={"enabled": True})
        result = (await client.post("/api/connections/models/test")).json()
        assert result["success"] is False and result["status"] == "disconnected"
        stored = next(
            row
            for row in (await client.get("/api/connections")).json()
            if row["service_type"] == "models"
        )
        assert stored["enabled"] is False and stored["status"] == "disconnected"
