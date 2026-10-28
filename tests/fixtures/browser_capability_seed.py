"""One owned local fixture posting for browser revocation acceptance."""

import asyncio
import json
from datetime import UTC, datetime

from app.application.job.discovery import normalize_raw_job
from app.domain.common.clock import UuidGenerator
from app.domain.common.ids import CandidateId
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from tests.fixtures.acceptance_app import FixtureSource, fixture_settings


async def seed():
    engine = build_engine(fixture_settings())
    try:
        raw = await FixtureSource().get_job("http://127.0.0.1:18931/")
        job = normalize_raw_job(raw, id_generator=UuidGenerator())
        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            saved = await uow.repositories.job_store.save_discovered(
                candidate_id=CandidateId("a6d63512-b6a0-4f27-84c3-1c3cabc14019"),
                jobs=(job,),
                discovered_at=datetime.now(UTC),
            )
            await uow.commit()
        return {"job_id": str(saved[0].id)}
    finally:
        await engine.dispose()


if __name__ == "__main__":
    print(json.dumps(asyncio.run(seed())))
