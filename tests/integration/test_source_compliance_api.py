"""Unimplemented source administration is hidden and cannot weaken compliance."""

from uuid import uuid4

import httpx
import pytest

from app.domain.common.ids import CandidateId
from app.domain.ports import Principal
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.sources.registry import SourceRegistry
from app.interfaces.api.app import create_app
from app.interfaces.api.routers import assistant
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.integration


async def test_source_administration_is_unsupported_and_not_a_public_write_surface(
    settings,
):
    engine = build_engine(settings)
    registry = SourceRegistry()
    app = create_app(settings=settings, sources=registry)
    owner = CandidateId(str(uuid4()))
    app.dependency_overrides[get_principal] = lambda: Principal(owner, is_local=True)
    app.dependency_overrides[assistant.get_uow] = lambda: SqlAlchemyUnitOfWork(
        engine=engine
    )
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            paths = app.openapi()["paths"]
            # The LinkedIn session handoff is a person signing in on their own
            # profile, not source administration: no board can be added,
            # altered or re-allowed through it.
            public_sources = {
                path
                for path in paths
                if path.startswith("/api/sources")
                and not path.startswith("/api/sources/linkedin/session")
            }
            assert not public_sources
            caps = (await client.get("/api/assistant/capabilities")).json()
            admin = next(
                item for item in caps if item["name"] == "source_administration"
            )
            assert (
                admin["state"] == "unavailable" and admin["reason"] == "NOT_SUPPORTED"
            )
            assert (
                await client.post(
                    "/api/sources", json={"url": "https://unapproved.example"}
                )
            ).status_code == 404
            assert (
                await client.post(
                    "/api/sources/fixture/compliance", json={"allow": True}
                )
            ).status_code == 404
            assert not registry.job_sources()
    finally:
        await engine.dispose()
