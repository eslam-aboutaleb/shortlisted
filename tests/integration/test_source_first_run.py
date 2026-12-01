"""First-run source honesty: the catalog endpoint and the no-source blocker (#26)."""

from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from app.config.settings import Settings
from app.domain.common.ids import CandidateId
from app.domain.ports import Principal
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import connections
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.integration


def _app(settings: Settings, engine) -> FastAPI:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(connections.router, prefix="/api")
    app.state.settings = settings
    app.dependency_overrides[get_principal] = lambda: Principal(
        CandidateId(str(uuid4())), is_local=True
    )
    app.dependency_overrides[connections.get_uow] = lambda: SqlAlchemyUnitOfWork(engine=engine)
    return app


def _feeds_off(sources):
    """The free feeds are on by default; a test about "nothing configured" turns them off."""
    return sources.model_copy(
        update={
            name: getattr(sources, name).model_copy(update={"enabled": False})
            for name in (
                "remotive",
                "arbeitnow",
                "remoteok",
                "himalayas",
                "weworkremotely",
                "wuzzuf",
                "bayt",
            )
        }
    )


async def _catalog(app: FastAPI) -> dict:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://t") as c:
        response = await c.get("/api/connections/search/catalog")
    assert response.status_code == 200, response.text
    return response.json()


async def test_empty_deployment_reports_no_source_blocker_not_search_ready(settings):
    engine = build_engine(settings)
    try:
        body = await _catalog(
            _app(
                settings.model_copy(update={"sources": _feeds_off(type(settings.sources)())}),
                engine,
            )
        )
    finally:
        await engine.dispose()
    assert body["search_ready"] is False
    assert body["blocker"]["code"] == "NO_JOB_SOURCE_CONFIGURED"
    assert all(p["status"] != "configured" for p in body["providers"])
    ids = {p["provider_id"] for p in body["providers"]}
    assert {"adzuna", "usajobs", "google_cse", "remotive"} <= ids


async def test_unimplemented_credentials_do_not_make_search_ready(settings):
    engine = build_engine(settings)
    configured = settings.model_copy(
        update={
            "sources": _feeds_off(
                type(settings.sources)(
                    adzuna={"adzuna_app_id": "id", "adzuna_app_key": "key"},
                    usajobs={"usajobs_api_key": "k", "usajobs_email": "a@b.test"},
                )
            )
        }
    )
    try:
        body = await _catalog(_app(configured, engine))
    finally:
        await engine.dispose()
    assert body["search_ready"] is False
    by_id = {p["provider_id"]: p for p in body["providers"]}
    for provider_id in ("adzuna", "usajobs"):
        assert by_id[provider_id]["status"] != "configured"
        assert by_id[provider_id]["implemented"] is False


async def test_configured_remotive_makes_search_ready_without_leaking_config(settings):
    engine = build_engine(settings)
    sources = type(settings.sources)(
        remotive={"enabled": True}, greenhouse={"boards": ["secret-board"]}
    )
    try:
        body = await _catalog(_app(settings.model_copy(update={"sources": sources}), engine))
    finally:
        await engine.dispose()
    assert body["search_ready"] is True
    assert body["blocker"] is None
    by_id = {p["provider_id"]: p for p in body["providers"]}
    assert by_id["remotive"]["status"] == "configured"
    assert by_id["greenhouse"]["board_count"] == 1
    assert "secret-board" not in str(body)
