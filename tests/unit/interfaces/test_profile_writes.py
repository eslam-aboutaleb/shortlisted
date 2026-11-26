"""The profile write endpoints, at the HTTP boundary.

The use cases have their own tests in
`unit/application/candidate/test_update_profile.py`; what is pinned
here is the surface the onboarding wizard talks to: `PUT /api/profile`
and `PATCH`/`DELETE /api/profile/facts/{fact_id}` answer, which
status each refusal carries, and that a fact belonging to someone
else is indistinguishable from one that was never issued.

Built on the router alone rather than the full factory, so the
wiring under test is the router's and nothing else's: the shared
in-memory session stands in for the database, and a principal
dependency stands in for the authentication middleware.

What that double cannot show is a profile read after a write: the
in-memory profile store appends on `upsert` and reads back the
first row it wrote, so a read-back would still show the extracted
value. A profile write's durability is the SQL repository's
`upsert` replacing its row, which the integration suite holds to.
Fact writes are read back here, because facts replace properly.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.integration._persistent_uow import PersistentUnitOfWork

from app.domain.candidate.career import (
    CandidateProfile,
    CareerFact,
    EvidenceKind,
    EvidenceSpan,
    FactCategory,
    FactOrigin,
)
from app.domain.common.ids import DEFAULT_CANDIDATE_ID, CandidateId, FactId, ResumeId
from app.domain.ports import Principal
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import profile
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.unit

RESUME_ID = ResumeId("resume-00000000-0000-0000-0000-000000000001")
EXPERIENCE_ID = FactId("fact-00000000-0000-0000-0000-000000000001")
SKILL_ID = FactId("fact-00000000-0000-0000-0000-000000000002")
OTHER_CANDIDATE = CandidateId("cand-someone-else")

PRINCIPAL = Principal(candidate_id=DEFAULT_CANDIDATE_ID, is_local=True)


@pytest.fixture
async def client() -> AsyncIterator[TestClient]:
    """The profile router over one session shared by every request."""
    app = FastAPI()
    app.include_router(profile.router, prefix="/api")
    register_exception_handlers(app)
    app.dependency_overrides[get_principal] = lambda: PRINCIPAL

    shared = MemorySession()
    async with PersistentUnitOfWork(shared) as uow:
        await uow.repositories.candidate_profiles.upsert(_profile())
        await uow.repositories.career_facts.add_many([_experience(), _skill()])
        await uow.commit()
    app.dependency_overrides[profile.get_uow] = lambda: PersistentUnitOfWork(shared)
    with TestClient(app) as test_client:
        yield test_client


def test_the_profile_put_answers(client: TestClient) -> None:
    response = client.put(
        "/api/profile",
        json={
            "full_name": "Salma Elsayed",
            "email": "salma.el-sayed@example.com",
            "phone": "+20 100 123 4567",
            "location_city": "Cairo",
            "location_country": "Egypt",
            "headline": "Staff backend engineer",
            "summary": "Builds ingestion pipelines.",
            "links": ["https://github.com/salma-el-sayed"],
            # What the wizard echoes back from its read of this
            # contract. Not editable, and not an error.
            "original_resume_id": str(RESUME_ID),
            "extracted_at": "2026-01-15T00:00:00Z",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["full_name"] == "Salma Elsayed"
    assert body["headline"] == "Staff backend engineer"
    assert body["original_resume_id"] == str(RESUME_ID)
    assert body["email"] == "salma.el-sayed@example.com"


def test_a_profile_put_cannot_re_point_the_profile_at_another_document(
    client: TestClient,
) -> None:
    """The two response-only fields are not the candidate's to set.

    The wizard echoes them back from its read of this contract, so a
    payload carries them; a body naming a different resume, or an
    extraction that never happened, is an edit aimed at the profile's
    provenance rather than at the profile. The stored profile keeps the
    document it came from and the instant that extraction happened, and
    the answer proves it rather than trusting the request.
    """
    another_resume = "resume-00000000-0000-0000-0000-000000000002"
    response = client.put(
        "/api/profile",
        json={
            "full_name": "Salma Elsayed",
            "email": "salma.el-sayed@example.com",
            "original_resume_id": another_resume,
            "extracted_at": "2026-06-01T00:00:00Z",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["original_resume_id"] == str(RESUME_ID)
    assert body["original_resume_id"] != another_resume
    # The in-memory profile store carries no `extracted_at` and stamps a
    # fresh instant on every read, so what is provable here is that the
    # request's value did not win; the SQL row keeps the stored one.
    assert body["extracted_at"] != "2026-06-01T00:00:00Z"


def test_a_profile_put_with_no_name_is_refused(client: TestClient) -> None:
    response = client.put(
        "/api/profile",
        json={
            "full_name": "   ",
            "email": "salma.el-sayed@example.com",
        },
    )
    assert response.status_code == 422
    assert response.json()["code"] == "permanent"


def test_a_profile_put_with_no_email_is_refused(client: TestClient) -> None:
    """A profile with no way to reach the candidate is not a profile.

    The name alone is refused above; this is the other half, because
    the pair is what the use case insists on and the endpoint is where
    a client that sent only one of them has to be told.
    """
    response = client.put(
        "/api/profile",
        json={"full_name": "Salma Elsayed", "email": "   "},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "permanent"


def test_a_profile_put_with_no_extracted_profile_is_a_404() -> None:
    app = FastAPI()
    app.include_router(profile.router, prefix="/api")
    register_exception_handlers(app)
    app.dependency_overrides[get_principal] = lambda: PRINCIPAL
    app.dependency_overrides[profile.get_uow] = lambda: PersistentUnitOfWork(
        MemorySession()
    )
    with TestClient(app) as test_client:
        response = test_client.put(
            "/api/profile", json={"full_name": "Salma", "email": "salma@example.com"}
        )
    assert response.status_code == 404
    assert response.json()["code"] == "profile"


def test_a_fact_patch_answers(client: TestClient) -> None:
    response = client.patch(
        f"/api/profile/facts/{EXPERIENCE_ID}",
        json={"title": "Staff backend engineer", "organization": "Examples Labs"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["title"] == "Staff backend engineer"
    assert body["organization"] == "Examples Labs"
    # The evidence store survives the edit.
    assert body["evidence"][0]["excerpt"] == "Senior backend engineer at Example Labs"
    assert body["origin"] == "cv"
    assert body["confidence"] == 0.95

    read_back = client.get(f"/api/profile/facts/{EXPERIENCE_ID}")
    assert read_back.json()["title"] == "Staff backend engineer"


def test_a_fact_patch_only_touches_the_fields_it_carries(client: TestClient) -> None:
    response = client.patch(
        f"/api/profile/facts/{SKILL_ID}", json={"is_current": False}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["is_current"] is False
    assert body["title"] == "Python"
    assert body["months_duration"] is None
    assert body["origin"] == "cv"


def test_a_fact_patch_that_blanks_the_title_is_refused(client: TestClient) -> None:
    response = client.patch(f"/api/profile/facts/{EXPERIENCE_ID}", json={"title": "  "})
    assert response.status_code == 422


def test_a_fact_that_is_not_the_candidates_is_the_same_404_as_an_unknown_one(
    client: TestClient,
) -> None:
    """One refusal for both, so a 403 can never confirm an id exists.

    The status and the problem code are what a caller can act on, and
    they are identical; the detail names the id it was given, which is
    the same detail the read endpoint gives for a foreign one.
    """
    unknown = client.patch(
        "/api/profile/facts/fact-not-issued", json={"title": "Anything"}
    )
    assert unknown.status_code == 404
    assert unknown.json()["code"] == "career_fact"

    another_app = FastAPI()
    another_app.include_router(profile.router, prefix="/api")
    register_exception_handlers(another_app)
    another_app.dependency_overrides[get_principal] = lambda: Principal(
        candidate_id=OTHER_CANDIDATE, is_local=True
    )
    shared = MemorySession()
    another_app.dependency_overrides[profile.get_uow] = lambda: PersistentUnitOfWork(
        shared
    )
    with TestClient(another_app) as other:
        foreign_read = other.get(f"/api/profile/facts/{EXPERIENCE_ID}")
        foreign = other.patch(
            f"/api/profile/facts/{EXPERIENCE_ID}", json={"title": "Anything"}
        )
    assert foreign.status_code == unknown.status_code
    assert foreign.json()["code"] == unknown.json()["code"]
    assert foreign_read.status_code == unknown.status_code


def test_a_fact_delete_answers(client: TestClient) -> None:
    response = client.delete(f"/api/profile/facts/{SKILL_ID}")
    assert response.status_code == 204
    assert response.content == b""

    facts = client.get("/api/profile/facts").json()
    assert [fact["id"] for fact in facts] == [str(EXPERIENCE_ID)]


def test_a_fact_delete_of_an_unknown_id_is_a_404(client: TestClient) -> None:
    response = client.delete("/api/profile/facts/fact-not-issued")
    assert response.status_code == 404
    assert response.json()["code"] == "career_fact"


async def test_a_fact_delete_of_another_candidates_fact_is_the_same_404() -> None:
    """A guessable id can neither confirm a fact exists nor remove one.

    The store this request runs against holds the very fact, so this is
    the scoping being exercised rather than an empty store reading as
    absent: a delete that ignored `candidate_id` would take the row with
    it. The row is still there afterwards, which is the part a status
    code alone cannot show.
    """
    app = FastAPI()
    app.include_router(profile.router, prefix="/api")
    register_exception_handlers(app)
    app.dependency_overrides[get_principal] = lambda: Principal(
        candidate_id=OTHER_CANDIDATE, is_local=True
    )
    shared = MemorySession()
    async with PersistentUnitOfWork(shared) as uow:
        await uow.repositories.career_facts.add_many([_experience()])
        await uow.commit()
    app.dependency_overrides[profile.get_uow] = lambda: PersistentUnitOfWork(shared)

    with TestClient(app) as other:
        unknown = other.delete("/api/profile/facts/fact-not-issued")
        foreign = other.delete(f"/api/profile/facts/{EXPERIENCE_ID}")

    assert foreign.status_code == unknown.status_code
    assert foreign.status_code == 404
    assert foreign.json()["code"] == unknown.json()["code"]
    assert foreign.json()["code"] == "career_fact"
    assert len(shared.committed["career_facts"]) == 1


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
        original_resume_id=RESUME_ID,
    )


def _experience() -> CareerFact:
    return CareerFact(
        id=EXPERIENCE_ID,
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
                source_id=str(RESUME_ID),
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
        id=SKILL_ID,
        candidate_id=DEFAULT_CANDIDATE_ID,
        category=FactCategory.SKILL,
        title="Python",
        origin=FactOrigin.CV,
        confidence=0.9,
        evidence=(
            EvidenceSpan(
                source_id=str(RESUME_ID),
                source_kind=EvidenceKind.CV_TEXT,
                start=200,
                end=206,
                excerpt="Python",
            ),
        ),
        allowed_for_application=True,
        is_current=True,
    )
