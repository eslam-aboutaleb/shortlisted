"""Integration tests for the profile read API (spec §2.6.2).

The onboarding wizard's extraction review reads the profile
and its career facts after a CV is uploaded and extracted.
These pin the read surface: a candidate with nothing
extracted yet gets a 404 profile and an empty fact list,
and every fact carries the evidence that grounds it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime

import pytest
from _persistent_uow import PersistentUnitOfWork
from fastapi.testclient import TestClient

from app.config.settings import Settings
from app.domain.candidate.career import (
    CandidateProfile,
    CareerFact,
    EvidenceKind,
    EvidenceSpan,
    FactCategory,
    FactOrigin,
)
from app.domain.common.ids import DEFAULT_CANDIDATE_ID, FactId, ResumeId
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.interfaces.api.app import create_app
from app.interfaces.api.routers import profile as profile_router

pytestmark = [pytest.mark.integration, pytest.mark.api]

_RESUME_ID = ResumeId("resume-00000000-0000-0000-0000-000000000001")
_EXPERIENCE_ID = FactId("fact-00000000-0000-0000-0000-000000000001")
_SKILL_ID = FactId("fact-00000000-0000-0000-0000-000000000002")


@pytest.fixture
async def client(settings: Settings) -> AsyncIterator[TestClient]:
    """The profile router on the real factory, over one shared UoW."""
    app = create_app(settings)
    shared_session = MemorySession()
    app.dependency_overrides[profile_router.get_uow] = lambda: PersistentUnitOfWork(
        shared_session
    )
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
async def seeded_client(settings: Settings) -> AsyncIterator[TestClient]:
    """A client whose shared session already holds a profile and facts."""
    app = create_app(settings)
    shared_session = MemorySession()
    async with PersistentUnitOfWork(shared_session) as uow:
        await uow.repositories.candidate_profiles.upsert(_profile())
        await uow.repositories.career_facts.add_many([_experience(), _skill()])
        await uow.commit()
    app.dependency_overrides[profile_router.get_uow] = lambda: PersistentUnitOfWork(
        shared_session
    )
    with TestClient(app) as test_client:
        yield test_client


def test_an_unextracted_profile_is_a_404(client: TestClient) -> None:
    response = client.get("/api/profile")
    assert response.status_code == 404
    body = response.json()
    assert body["code"] == "profile"
    assert "upload a CV" in body["detail"]


def test_the_fact_list_is_empty_before_extraction(client: TestClient) -> None:
    response = client.get("/api/profile/facts")
    assert response.status_code == 200
    assert response.json() == []


def test_the_profile_round_trips(seeded_client: TestClient) -> None:
    response = seeded_client.get("/api/profile")
    assert response.status_code == 200
    body = response.json()
    assert body["full_name"] == "Salma El-Sayed"
    assert body["email"] == "salma.el-sayed@example.com"
    assert body["location_city"] == "Cairo"
    assert body["links"] == ["https://github.com/salma-el-sayed"]
    assert body["original_resume_id"] == str(_RESUME_ID)


def test_every_fact_is_listed_with_its_evidence(
    seeded_client: TestClient,
) -> None:
    response = seeded_client.get("/api/profile/facts")
    assert response.status_code == 200
    facts = response.json()
    assert [fact["title"] for fact in facts] == [
        "Senior backend engineer",
        "Python",
    ]
    experience = facts[0]
    assert experience["category"] == "experience"
    assert experience["organization"] == "Example Labs"
    assert experience["months_duration"] == 18
    assert experience["origin"] == "cv"
    assert experience["confidence"] == 0.95
    assert experience["allowed_for_application"] is True
    span = experience["evidence"][0]
    assert span["source_kind"] == "cv_text"
    assert span["start"] == 12
    assert span["end"] == 120
    assert span["excerpt"] == "Senior backend engineer at Example Labs"


def test_one_fact_is_fetchable_by_id(seeded_client: TestClient) -> None:
    response = seeded_client.get(f"/api/profile/facts/{_EXPERIENCE_ID}")
    assert response.status_code == 200
    assert response.json()["title"] == "Senior backend engineer"


def test_an_unknown_fact_is_a_404(seeded_client: TestClient) -> None:
    response = seeded_client.get("/api/profile/facts/fact-elsewhere")
    assert response.status_code == 404
    assert response.json()["code"] == "career_fact"


def test_every_response_carries_a_trace_id(client: TestClient) -> None:
    response = client.get("/api/profile/facts", headers={"X-Trace-Id": "profile-trace"})
    assert response.headers["x-trace-id"] == "profile-trace"


def _profile() -> CandidateProfile:
    return CandidateProfile(
        candidate_id=DEFAULT_CANDIDATE_ID,
        full_name="Salma El-Sayed",
        email="salma.el-sayed@example.com",
        phone="+20 100 123 4567",
        location_city="Cairo",
        location_country="Egypt",
        headline="Backend engineer",
        summary="Builds ingestion pipelines.",
        links=("https://github.com/salma-el-sayed",),
        original_resume_id=_RESUME_ID,
        extracted_at=datetime(2026, 1, 15, tzinfo=UTC),
    )


def _experience() -> CareerFact:
    return CareerFact(
        id=_EXPERIENCE_ID,
        candidate_id=DEFAULT_CANDIDATE_ID,
        category=FactCategory.EXPERIENCE,
        title="Senior backend engineer",
        organization="Example Labs",
        description="Led the CV ingestion pipeline.",
        started_on=date(2023, 1, 1),
        ended_on=date(2024, 6, 30),
        months_duration=18,
        origin=FactOrigin.CV,
        confidence=0.95,
        evidence=(
            EvidenceSpan(
                source_id=str(_RESUME_ID),
                source_kind=EvidenceKind.CV_TEXT,
                start=12,
                end=120,
                excerpt="Senior backend engineer at Example Labs",
                section="experience",
            ),
        ),
        allowed_for_application=True,
        is_current=False,
    )


def _skill() -> CareerFact:
    return CareerFact(
        id=_SKILL_ID,
        candidate_id=DEFAULT_CANDIDATE_ID,
        category=FactCategory.SKILL,
        title="Python",
        origin=FactOrigin.CV,
        confidence=0.9,
        evidence=(
            EvidenceSpan(
                source_id=str(_RESUME_ID),
                source_kind=EvidenceKind.CV_TEXT,
                start=200,
                end=206,
                excerpt="Python",
            ),
        ),
        allowed_for_application=True,
        is_current=True,
    )
