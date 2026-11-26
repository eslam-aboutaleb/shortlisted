"""Policy replacement/revocation is serialized across real HTTP transactions."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import replace

import httpx
import pytest
from fastapi import FastAPI
from tests.integration.test_agent_baseline_sql import engine, migrated_database  # noqa: F401

from app.domain.common.ids import CandidateId
from app.domain.ports import Principal
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.routers import automation
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.integration


async def test_concurrent_policy_versions_and_revocation_never_restore_old_authority(
    engine,
):  # noqa: F811
    owner = CandidateId(f"policy-{uuid.uuid4()}")
    app = FastAPI()
    app.include_router(automation.router)
    app.dependency_overrides[get_principal] = lambda: Principal(
        candidate_id=owner, is_local=True
    )
    app.dependency_overrides[automation.get_uow] = lambda: SqlAlchemyUnitOfWork(
        engine=engine
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        responses = await asyncio.gather(
            *(
                client.post(
                    "/automation/policy",
                    json={
                        "mode": "REVIEW_EACH",
                        "roles": [f"Role {i}"],
                        "schedule": "0 9 * * *",
                    },
                )
                for i in range(4)
            )
        )
        assert all(response.status_code == 200 for response in responses)
        versions = sorted(
            (response.json() for response in responses),
            key=lambda p: p["policy_version"],
        )
        assert [p["policy_version"] for p in versions] == [1, 2, 3, 4]
        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            repo = uow.repositories.automation_policies
            for policy in versions[:-1]:
                assert (
                    await repo.get(policy["id"], candidate_id=owner)
                ).revoked_at is not None
            # Emulate legacy history whose superseded versions were never revoked.
            first = await repo.get(versions[0]["id"], candidate_id=owner)
            await repo.update(replace(first, revoked_at=None))
            await uow.commit()

        assert (await client.delete("/automation/policy/revoke")).status_code == 200
        assert (await client.get("/automation/policy")).status_code == 404
        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            scheduled = (
                await uow.repositories.automation_policies.list_active_for_scheduling()
            )
            assert not any(policy.candidate_id == owner for policy in scheduled)
            assert (
                await uow.repositories.automation_policies.get_active(
                    CandidateId("another")
                )
                is None
            )
        recreated = await client.post(
            "/automation/policy", json={"mode": "PREPARE_ONLY"}
        )
        assert recreated.status_code == 200
        assert recreated.json()["policy_version"] == 5
