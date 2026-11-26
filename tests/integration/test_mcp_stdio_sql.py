"""Independent MCP clients inspect actual owned PostgreSQL data through the launcher."""

import asyncio
import json
import shutil
import subprocess
import sys
from uuid import uuid4

import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from tests.integration.test_jobs_api import _job
from tests.integration.test_mcp_stdio import BACKEND, _connect, _params, _serve

from app.config.settings import McpServerSettings
from app.domain.common.ids import CandidateId
from app.domain.ports import Principal
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import mcp_facade
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("client", ["python", "typescript"])
async def test_stdio_clients_inspect_real_owned_jobs_and_refuse_foreign_ids(
    settings, client
):
    owner, other = CandidateId(str(uuid4())), CandidateId(str(uuid4()))
    # The fixture HTTP server runs on another event loop; never share pooled connections.
    engine = create_async_engine(settings.database.url, poolclass=NullPool)

    def factory():
        return SqlAlchemyUnitOfWork(engine=engine)

    owned = _job(owner, 1, title="Owned PostgreSQL Engineer")
    foreign = _job(other, 2, title="Private other candidate posting")
    app = FastAPI()
    register_exception_handlers(app)
    app.state.settings = settings.model_copy(
        update={
            "mcp_server": McpServerSettings(
                enabled=True,
                scopes=["jobs:read"],
            )
        }
    )
    app.include_router(mcp_facade.router, prefix="/api")
    app.dependency_overrides[get_principal] = lambda: Principal(owner, is_local=True)
    app.dependency_overrides[mcp_facade.get_uow] = factory
    try:
        async with factory() as uow:
            await uow.repositories.jobs.upsert(owned)
            await uow.repositories.jobs.upsert(foreign)
            await uow.commit()
        for url in _serve(app):
            params = _params(url)
            if client == "python":
                async with _connect(params) as session:
                    await session.initialize()
                    page = await session.call_tool("list_jobs", {})
                    assert page.structuredContent["data"]["jobs"][0]["id"] == str(
                        owned.id
                    )
                    result = await session.call_tool(
                        "get_job", {"job_id": str(owned.id)}
                    )
                    assert (
                        result.structuredContent["data"]["job"]["title"] == owned.title
                    )
                    denied = await session.call_tool(
                        "get_job", {"job_id": str(foreign.id)}
                    )
                    assert denied.structuredContent["error"]["code"] == "not_found"
            else:
                clients = BACKEND.parent / "tests" / "mcp_clients"
                node = shutil.which("node")
                if (
                    node is None
                    or not (clients / "node_modules/@modelcontextprotocol/sdk").exists()
                ):
                    pytest.skip("Install the pinned TypeScript SDK client")
                env = {
                    **params.env,
                    "MCP_SMOKE_JOB_ID": str(owned.id),
                    "MCP_FOREIGN_JOB_ID": str(foreign.id),
                }
                result = await asyncio.to_thread(
                    subprocess.run,
                    [node, str(clients / "stdio.mjs"), sys.executable, str(BACKEND)],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                assert result.returncode == 0, result.stderr
                assert json.loads(result.stdout)["passed"] is True
    finally:
        await engine.dispose()
