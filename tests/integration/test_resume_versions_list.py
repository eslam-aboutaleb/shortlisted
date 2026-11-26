"""Real SQL lineage, immutable tailoring IDs and owner-scoped artifact availability."""

from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from tests.unit.application.resume.test_tailoring import _document

from app.application.resume.tailoring import tailor_resume
from app.domain.common.ids import CandidateId, ResumeId
from app.domain.ports import Principal
from app.domain.resume import TailoringRequest
from app.infrastructure.crypto.cipher import AesGcmCipher, EnvMasterKeyProvider
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.storage.local import LocalStorage
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import resumes
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.integration


async def test_owned_lineage_lists_actual_documents_and_tailoring_receipts(
    settings, tmp_path
):
    engine = build_engine(settings)
    owner, other = CandidateId(str(uuid4())), CandidateId(str(uuid4()))
    storage = LocalStorage(
        root=tmp_path,
        cipher=AesGcmCipher(
            EnvMasterKeyProvider("AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=")
        ),
    )
    stored = await storage.put(
        b"owned CV", content_type="text/plain", owner=owner, prefix="resumes"
    )
    now = datetime.now(UTC)
    original = replace(
        _document(),
        id=ResumeId(str(uuid4())),
        candidate_id=owner,
        storage_object_id=stored.object_id,
        uploaded_at=now,
    )
    current = Principal(owner, is_local=True)
    app = FastAPI()
    app.include_router(resumes.router, prefix="/api")
    register_exception_handlers(app)
    app.dependency_overrides[get_principal] = lambda: current
    app.dependency_overrides[resumes.get_uow] = lambda: SqlAlchemyUnitOfWork(
        engine=engine
    )
    app.dependency_overrides[resumes.get_storage] = lambda: storage
    try:
        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            await uow.repositories.resumes.add(original)
            await uow.commit()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            path = f"/api/resumes/{original.id}/versions"
            created = await client.post(path, json={"label": "Backend"})
            assert created.status_code == 201, created.text
            child_id = ResumeId(created.json()["id"])
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                tailored = await tailor_resume(
                    uow=uow,
                    request=TailoringRequest(
                        candidate_id=owner,
                        resume_id=child_id,
                        job_description="Python role",
                        instructions="Preserve source claims",
                    ),
                    operations=(),
                    prompt_version="fixture",
                )
            version = tailored.version
            response = await client.get(path)
            assert response.status_code == 200, response.text
            items = response.json()
            assert [item["id"] for item in items] == [
                str(original.id),
                str(child_id),
                version.id,
            ]
            assert [item["selectable"] for item in items] == [True, True, False]
            assert [item["artifact_available"] for item in items] == [True, True, False]
            assert items[1]["parent_resume_id"] == str(original.id)
            assert (
                items[2]["resume_id"] == str(child_id)
                and items[2]["version_number"] == 1
            )
            assert all(item["created_at"] for item in items)
            assert original.text not in response.text
            temporary = await client.post(path, json={"label": "Temporary"})
            temporary_id = temporary.json()["id"]
            assert temporary_id in {
                row["id"] for row in (await client.get(path)).json()
            }
            assert (
                await client.delete(f"/api/resumes/{temporary_id}")
            ).status_code == 204
            assert temporary_id not in {
                row["id"] for row in (await client.get(path)).json()
            }
            current = Principal(other, is_local=True)
            assert (await client.get(path)).status_code == 404
            current = Principal(owner, is_local=True)
            await storage.delete(stored.object_id, owner=owner)
            items = (await client.get(path)).json()
            assert not any(item["artifact_available"] for item in items)
            assert [item["id"] for item in items] == [
                str(original.id),
                str(child_id),
                version.id,
            ]
    finally:
        await engine.dispose()
