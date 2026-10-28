"""Encrypted synthetic CVs for real-API functional diagnostic acceptance."""

import asyncio
import json
from uuid import uuid4

from app.application.candidate.ingest_cv import upload_resume
from app.domain.common.ids import CandidateId
from app.infrastructure.crypto.cipher import AesGcmCipher, EnvMasterKeyProvider
from app.infrastructure.crypto.document_parser import CompositeDocumentParser
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.storage.local import LocalStorage
from tests.fixtures.acceptance_app import fixture_settings


async def seed():
    settings = fixture_settings()
    engine = build_engine(settings)
    storage = LocalStorage(
        root=settings.storage.local_root,
        cipher=AesGcmCipher(EnvMasterKeyProvider(settings.security.master_key)),
    )
    documents = []
    try:
        for owner in (
            CandidateId("a6d63512-b6a0-4f27-84c3-1c3cabc14019"),
            CandidateId(str(uuid4())),
        ):
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                result = await upload_resume(
                    uow=uow,
                    storage=storage,
                    parser=CompositeDocumentParser(),
                    candidate_id=owner,
                    filename=f"probe-{uuid4()}.txt",
                    content_type="text/plain",
                    data=(
                        f"Fixture Candidate\nPython Engineer\nDocumented queues.\n{uuid4()}"
                    ).encode(),
                )
                documents.append(result.document)
        return {
            "resume_id": str(documents[0].id),
            "filename": documents[0].filename,
            "foreign_id": str(documents[1].id),
        }
    finally:
        await engine.dispose()


if __name__ == "__main__":
    print(json.dumps(asyncio.run(seed())))
