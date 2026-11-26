"""Fresh SQL revocation wins over an in-flight selected-CV diagnostic."""

import asyncio
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from app.application.candidate.ingest_cv import upload_resume
from app.domain.common.ids import CandidateId
from app.domain.connections.capability import ServiceType
from app.domain.ports import Principal
from app.infrastructure.crypto.cipher import AesGcmCipher, EnvMasterKeyProvider
from app.infrastructure.crypto.document_parser import CompositeDocumentParser
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.storage.local import LocalStorage
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import connections, resumes
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.integration


async def test_revocation_during_functional_parse_cannot_restore_connection(settings):
    owner = CandidateId(str(uuid4()))
    engine = build_engine(settings)
    storage = LocalStorage(
        root=settings.storage.local_root,
        cipher=AesGcmCipher(
            EnvMasterKeyProvider("AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=")
        ),
    )
    parser = CompositeDocumentParser()
    entered, proceed = asyncio.Event(), asyncio.Event()

    class SlowParser:
        def supports(self, filename, content_type):
            return parser.supports(filename, content_type)

        async def parse(self, data, *, filename):
            entered.set()
            await proceed.wait()
            return await parser.parse(data, filename=filename)

    def factory():
        return SqlAlchemyUnitOfWork(engine=engine)

    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(connections.router, prefix="/api")
    app.dependency_overrides[get_principal] = lambda: Principal(owner, is_local=True)
    app.dependency_overrides[connections.get_uow] = factory
    app.dependency_overrides[resumes.get_storage] = lambda: storage
    app.dependency_overrides[resumes.get_parser] = SlowParser
    try:
        async with factory() as uow:
            document = (
                await upload_resume(
                    uow=uow,
                    storage=storage,
                    parser=parser,
                    candidate_id=owner,
                    filename="cv.txt",
                    content_type="text/plain",
                    data=b"Fixture Candidate\nPython Engineer\nDocumented experience with queues.",
                )
            ).document
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            assert (
                await client.post(
                    "/api/connections/cv_parser/configure", json={"enabled": True}
                )
            ).status_code == 200
            task = asyncio.create_task(
                client.post(
                    "/api/connections/cv_parser/functional-test",
                    json={
                        "resume_id": str(document.id),
                        "expected_fields": ["Python Engineer"],
                    },
                )
            )
            try:
                await asyncio.wait_for(entered.wait(), timeout=5)
                assert (
                    await client.post("/api/connections/cv_parser/disconnect")
                ).status_code == 200
                proceed.set()
                result = await asyncio.wait_for(task, timeout=5)
                assert result.status_code == 403
                assert result.json()["rule"] == "USER_DISABLED"
            finally:
                proceed.set()
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        async with factory() as uow:
            stored = await uow.repositories.tool_connections.get(
                ServiceType.CV_PARSER, candidate_id=str(owner)
            )
            assert stored is not None and stored.enabled is False
            assert stored.metadata == {}
            assert stored.last_tested_at is None
    finally:
        await engine.dispose()
