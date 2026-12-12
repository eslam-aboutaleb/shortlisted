"""`POST /api/search/parse`: the model's reading of a typed query, clamped.

The route, the prompt registry and the clamping helpers are real; the model
is the scripted `FakeLLMProvider`. What is pinned: nothing the model says
reaches the search unless it is a bounded term or a member of the enum's own
vocabulary, and any failure answers `understood: false` so the search box
still runs what the candidate typed.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.domain.common.ids import DEFAULT_CANDIDATE_ID
from app.domain.common.text_norm import Seniority
from app.domain.job.workplace import RemoteType
from app.domain.ports import Principal
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import discovery
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.unit

PRINCIPAL = Principal(candidate_id=DEFAULT_CANDIDATE_ID, is_local=True)


def _client(llm: Any) -> TestClient:
    app = FastAPI()
    app.include_router(discovery.router, prefix="/api")
    register_exception_handlers(app)
    app.dependency_overrides[get_principal] = lambda: PRINCIPAL
    app.state.llm = llm
    return TestClient(app)


def _parse(llm: Any, query: str = "senior ML roles in Cairo, hybrid") -> dict[str, Any]:
    with _client(llm) as client:
        response = client.post("/api/search/parse", json={"query": query})
    assert response.status_code == 200, response.text
    return dict(response.json())


def _llm(parsed: dict[str, Any]) -> FakeLLMProvider:
    llm = FakeLLMProvider()
    llm.when(purpose="job_matching").returns(parsed)
    return llm


def test_a_named_search_becomes_overrides_and_a_plain_summary() -> None:
    body = _parse(
        _llm(
            {
                "roles": ["ML Engineer", "Data Scientist"],
                "locations": ["Cairo"],
                "technologies": ["Python"],
                "workplace_types": ["hybrid"],
                "seniority_levels": ["senior"],
                "employment_types": ["full_time"],
            }
        )
    )
    assert body["understood"] is True
    assert body["query"] == "senior ML roles in Cairo, hybrid"
    overrides = body["overrides"]
    assert overrides["included_roles"] == ["ML Engineer", "Data Scientist"]
    assert overrides["locations"] == ["Cairo"]
    assert overrides["technologies"] == ["Python"]
    assert overrides["workplace_types"] == ["HYBRID"]
    assert overrides["seniority_levels"] == ["SENIOR"]
    assert overrides["employment_types"] == ["full_time"]
    assert body["summary"] == (
        "ML Engineer or Data Scientist · Hybrid · Senior · in Cairo · Full_time"
    )


def test_stray_enum_values_and_junk_terms_are_dropped_not_rejected() -> None:
    body = _parse(
        _llm(
            {
                "roles": ["  ML Engineer ", "ml engineer", "", 7, "x" * 200],
                "locations": "Cairo",
                "workplace_types": ["MANAGER", "remote", "REMOTE", "unknown"],
                "seniority_levels": ["wizard", "UNKNOWN", "mid"],
                "employment_types": "full_time",
            }
        )
    )
    overrides = body["overrides"]
    assert overrides["included_roles"] == ["ML Engineer", "x" * 80]
    assert overrides["locations"] is None
    assert overrides["workplace_types"] == ["REMOTE"]
    assert overrides["seniority_levels"] == ["MID"]
    assert overrides["employment_types"] is None
    assert body["understood"] is True


def test_terms_are_capped() -> None:
    body = _parse(_llm({"roles": [f"role {i}" for i in range(60)]}))
    assert len(body["overrides"]["included_roles"]) == 24


def test_a_greeting_names_nothing_and_is_not_understood() -> None:
    body = _parse(_llm({"roles": [], "locations": []}), query="hello there")
    assert body["understood"] is False
    assert body["summary"] == ""
    assert body["overrides"]["included_roles"] is None


def test_a_reply_that_is_not_an_object_is_not_understood() -> None:
    body = _parse(_llm({}), query="???")
    assert body["understood"] is False


def test_a_failing_model_still_answers_so_the_search_can_run() -> None:
    llm = FakeLLMProvider()
    llm.reachable = False
    body = _parse(llm, query="ML jobs")
    assert body["understood"] is False
    assert body["query"] == "ML jobs"


def test_no_model_at_all_is_not_an_error() -> None:
    body = _parse(None, query="ML jobs")
    assert body["understood"] is False


def test_an_empty_or_oversized_query_is_refused_by_validation() -> None:
    with _client(None) as client:
        assert client.post("/api/search/parse", json={"query": ""}).status_code == 422
        assert client.post("/api/search/parse", json={"query": "x" * 501}).status_code == 422


def test_the_summary_limits_each_clause_to_three_items() -> None:
    summary = discovery._override_summary(
        discovery.SearchOverrides(
            included_roles=["a", "b", "c", "d"],
            locations=["l1", "l2", "l3", "l4"],
            workplace_types=[RemoteType.REMOTE, RemoteType.HYBRID],
            seniority_levels=[Seniority.SENIOR, Seniority.LEAD],
        )
    )
    assert summary == "a or b or c · Remote or Hybrid · Senior or Lead · in l1 or l2 or l3"
    assert discovery._override_summary(discovery.SearchOverrides()) == ""


def test_worldwide_hiring_is_separate_from_residence_and_search_market() -> None:
    body = _parse(
        _llm(
            {
                "roles": ["AI engineer"],
                "locations": ["US", "worldwide"],
                "workplace_types": ["REMOTE"],
                "seniority_levels": ["SENIOR"],
                "technologies": ["Python"],
                "employment_types": ["CONTRACT"],
                "eligibility_country": "EG",
                "include_worldwide_remote": True,
                "remote_scope": "global",
            }
        ),
        "US employers hiring worldwide; I live in Egypt",
    )
    overrides = body["overrides"]
    assert overrides["locations"] == ["US"]
    assert overrides["eligibility_country"] == "EG"
    assert overrides["include_worldwide_remote"] is True
    assert overrides["remote_scope"] == "global"
    assert overrides["employment_types"] == ["contract"]
    assert "resident in EG" in body["summary"]


def test_invalid_residence_and_non_boolean_worldwide_are_not_accepted() -> None:
    body = _parse(
        _llm(
            {
                "roles": [],
                "locations": [],
                "workplace_types": [],
                "seniority_levels": [],
                "technologies": [],
                "employment_types": [],
                "eligibility_country": "ZZ",
                "include_worldwide_remote": "yes",
            }
        )
    )
    assert body["overrides"]["eligibility_country"] is None
    assert body["overrides"]["include_worldwide_remote"] is None
