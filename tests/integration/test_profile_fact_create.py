"""User-authored facts persist with explicit provenance and candidate ownership."""

from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from app.domain.candidate.career import CareerKnowledgeBase
from app.domain.common.ids import CandidateId
from app.domain.ports import Principal
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import profile
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.integration


async def test_manual_fact_creation_preserves_provenance_and_ownership(settings):
    engine = build_engine(settings)
    owner, other = CandidateId(str(uuid4())), CandidateId(str(uuid4()))
    current = Principal(owner, is_local=True)
    app = FastAPI()
    app.include_router(profile.router, prefix="/api")
    register_exception_handlers(app)
    app.dependency_overrides[get_principal] = lambda: current
    app.dependency_overrides[profile.get_uow] = lambda: SqlAlchemyUnitOfWork(
        engine=engine
    )
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            body = {
                "category": "skill",
                "title": "Python",
                "statement": "I build Python services.",
            }
            for forged in (
                {"origin": "cv"},
                {"evidence": [{"source_id": "foreign"}]},
                {"candidate_id": str(other)},
                {"statement": ""},
            ):
                assert (
                    await client.post("/api/profile/facts", json={**body, **forged})
                ).status_code == 422
            created = await client.post("/api/profile/facts", json=body)
            assert created.status_code == 201, created.text
            fact = created.json()
            assert fact["origin"] == "user" and fact["allowed_for_application"] is False
            assert fact["evidence"][0]["source_kind"] == "user_input"
            assert fact["evidence"][0]["excerpt"] == body["statement"]
            identity = fact["id"]
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                stored_facts = await uow.repositories.career_facts.list_for_candidate(
                    candidate_id=owner
                )
                assert (
                    stored_facts
                    and not CareerKnowledgeBase(
                        candidate_id=owner, facts=tuple(stored_facts)
                    ).facts
                )
            path = f"/api/profile/facts/{identity}"
            assert (await client.get(path)).json() == fact
            current = Principal(other, is_local=True)
            assert (await client.get(path)).status_code == 404
            assert (await client.delete(path)).status_code == 404
            current = Principal(owner, is_local=True)
            patched = await client.patch(path, json={"allowed_for_application": True})
            assert patched.status_code == 200
            assert patched.json()["origin"] == "user"
            assert patched.json()["evidence"] == fact["evidence"]
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                reviewed = await uow.repositories.career_facts.list_for_candidate(
                    candidate_id=owner
                )
                assert [
                    str(item.id)
                    for item in CareerKnowledgeBase(
                        candidate_id=owner, facts=tuple(reviewed)
                    ).facts
                ] == [identity]
            assert (await client.delete(path)).status_code == 204
            assert (await client.get(path)).status_code == 404
    finally:
        await engine.dispose()
