"""Selected-document diagnostics must reparse owned bytes without changing grants."""

from hashlib import sha256
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from tests.unit.interfaces.test_connections_router import client as client

from app.domain.candidate.career import ResumeDocument
from app.domain.common.ids import ResumeId
from app.interfaces.api.routers import connections, resumes

pytestmark = pytest.mark.unit


@pytest.fixture
def document(client):
    content = b"Fixture Candidate\nPython Engineer\nDocumented experience with queues."
    identity = ResumeId(str(uuid4()))
    from tests.unit.interfaces.test_connections_router import PRINCIPAL

    owner = PRINCIPAL.candidate_id
    stored = ResumeDocument(
        identity,
        owner,
        "cv.txt",
        "text/plain",
        sha256(content).hexdigest(),
        "opaque-ref",
        len(content),
        content.decode(),
    )
    import asyncio

    async def seed():
        async with client.app.dependency_overrides[connections.get_uow]() as uow:
            await uow.repositories.resumes.add(stored)
            await uow.commit()

    asyncio.run(seed())
    storage = AsyncMock()
    storage.get.return_value = content
    client.app.dependency_overrides[resumes.get_storage] = lambda: storage
    client.post("/api/connections/cv_parser/configure", json={"enabled": True})
    return stored, storage


def probe(client, resume_id, expected_fields):
    return client.post(
        "/api/connections/cv_parser/functional-test",
        json={"resume_id": str(resume_id), "expected_fields": expected_fields},
    )


def test_functional_parser_reparses_selected_cv_and_corroborates_fields(
    client, document
):
    stored, storage = document
    response = probe(client, stored.id, ["Fixture Candidate", "Python Engineer"])
    assert response.status_code == 200
    result = response.json()
    assert result["success"] is True
    assert result["probe_type"] == "functional"
    assert result["provenance"] == "candidate_selected_document"
    assert result["scope"] == "selected_cv_parse"
    assert result["provider"] == "CompositeDocumentParser"
    assert result["observed_at"]
    storage.get.assert_awaited_once_with("opaque-ref", owner=stored.candidate_id)
    cap = next(
        c
        for c in client.get("/api/connections").json()
        if c["service_type"] == "cv_parser"
    )
    assert cap["metadata"]["probe_scope"] == "selected_cv_parse"
    assert cap["scopes"] == []
    assert cap["operational"] is False
    assert "Fixture Candidate" not in str(cap)


def test_functional_parser_refuses_unowned_document_before_read(client, document):
    _, storage = document
    assert probe(client, uuid4(), ["Python"]).status_code == 404
    storage.get.assert_not_awaited()


def test_functional_parser_disabled_makes_zero_storage_calls(client, document):
    stored, storage = document
    client.post("/api/connections/cv_parser/disconnect")
    assert probe(client, stored.id, ["Python"]).status_code == 403
    storage.get.assert_not_awaited()


def test_functional_parser_missing_field_is_degraded_without_echoing_cv(
    client, document
):
    stored, _ = document
    response = probe(client, stored.id, ["Uncorroborated sensitive claim"])
    assert response.status_code == 200
    assert response.json()["success"] is False
    assert response.json()["status"] == "degraded"
    assert "Uncorroborated" not in response.text


def test_functional_parser_rejects_changed_stored_bytes(client, document):
    stored, storage = document
    storage.get.return_value = b"Changed bytes pretending to be the same CV"
    result = probe(client, stored.id, ["Changed bytes"])
    assert result.status_code == 200
    assert result.json()["success"] is False


def test_functional_parser_requires_explicit_fields(client, document):
    stored, _ = document
    assert probe(client, stored.id, []).status_code == 422
