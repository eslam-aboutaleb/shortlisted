from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from app.domain.common.ids import CandidateId
from app.domain.ports import Principal
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.models import AssistantMessage, AssistantThread
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.routers import assistant
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.integration


async def test_bulk_delete_includes_unloaded_threads_and_preserves_other_candidate(
    settings,
):
    engine = build_engine(settings)
    app = FastAPI()
    app.include_router(assistant.router, prefix="/api")
    owner, other = str(uuid4()), str(uuid4())
    app.dependency_overrides[get_principal] = lambda: Principal(
        CandidateId(owner), is_local=True
    )
    app.dependency_overrides[assistant.get_uow] = lambda: SqlAlchemyUnitOfWork(
        engine=engine
    )
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            ids = []
            for index in range(26):
                response = await client.post(
                    "/api/assistant/threads", json={"title": f"Saved {index}"}
                )
                assert response.status_code == 201
                ids.append(response.json()["id"])
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                session = uow.repositories.session
                foreign_id = uuid4()
                session.add(
                    AssistantThread(
                        id=foreign_id, candidate_id=other, title="Other candidate"
                    )
                )
                await session.flush()
                for thread_id in [*map(__import__("uuid").UUID, ids), foreign_id]:
                    session.add(
                        AssistantMessage(
                            id=uuid4(),
                            thread_id=thread_id,
                            role="user",
                            content="Private saved message",
                            provenance="USER_AUTHORITATIVE",
                        )
                    )
                await uow.commit()
            assert (
                len((await client.get("/api/assistant/threads?limit=15")).json()) == 15
            )
            assert (
                len(
                    (
                        await client.get("/api/assistant/threads?limit=15&offset=15")
                    ).json()
                )
                == 11
            )
            assert (await client.delete("/api/assistant/threads")).status_code == 422
            assert (
                await client.delete(f"/api/assistant/threads/{foreign_id}")
            ).status_code == 404
            deleted = await client.delete("/api/assistant/threads?confirm=true")
            assert deleted.json() == {"deleted_count": 26, "failed_ids": []}
            assert (await client.get("/api/assistant/threads")).json() == []
            assert (await client.delete("/api/assistant/threads?confirm=true")).json()[
                "deleted_count"
            ] == 0
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                session = uow.repositories.session
                assert await session.get(AssistantThread, foreign_id) is not None
                assert (
                    await session.scalar(
                        select(func.count())
                        .select_from(AssistantMessage)
                        .where(
                            AssistantMessage.thread_id.in_(
                                list(map(__import__("uuid").UUID, ids))
                            )
                        )
                    )
                    == 0
                )
                assert (
                    await session.scalar(
                        select(func.count())
                        .select_from(AssistantMessage)
                        .where(AssistantMessage.thread_id == foreign_id)
                    )
                    == 1
                )
    finally:
        await engine.dispose()
