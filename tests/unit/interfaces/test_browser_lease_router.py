"""Unit tests for browser control lease endpoints."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.integration._persistent_uow import PersistentUnitOfWork

from app.domain.common.ids import DEFAULT_CANDIDATE_ID
from app.domain.ports import Principal
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import browser_lease
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.unit

PRINCIPAL = Principal(candidate_id=DEFAULT_CANDIDATE_ID, is_local=True)


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.include_router(browser_lease.router, prefix="/api")
    register_exception_handlers(app)
    app.dependency_overrides[get_principal] = lambda: PRINCIPAL

    shared = MemorySession()
    app.dependency_overrides[browser_lease.get_uow] = lambda: PersistentUnitOfWork(
        shared
    )

    with TestClient(app) as test_client:
        yield test_client


@pytest.mark.parametrize("suffix", ["", "/takeover", "/handback"])
def test_foreign_or_missing_application_cannot_get_a_lease(
    client: TestClient, suffix: str
) -> None:
    url = f"/api/applications/not-owned/browser/lease{suffix}"
    response = client.get(url) if not suffix else client.post(url, json={})
    assert response.status_code == 404
