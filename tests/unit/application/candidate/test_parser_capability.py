"""A disabled parser cannot read or replace a candidate's document."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.application.candidate.ingest_cv import upload_resume
from app.application.resume.replace_resume import replace_resume
from app.domain.candidate.career import ResumeDocument
from app.domain.common.errors import BlockedError
from app.domain.common.ids import CandidateId, ResumeId
from app.domain.connections.capability import (
    ConnectionCapability,
    ConnectionStatus,
    ServiceType,
)
from app.infrastructure.db.uow import InMemoryUnitOfWork

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("replace_existing", [False, True])
async def test_disabled_parser_denies_before_parse_or_storage(replace_existing):
    owner = CandidateId("parser-owner")
    parser = SimpleNamespace(supports=Mock(return_value=True), parse=AsyncMock())
    storage = AsyncMock()
    async with InMemoryUnitOfWork() as uow:
        await uow.repositories.tool_connections.upsert(
            ConnectionCapability(
                ServiceType.CV_PARSER,
                "Parser",
                ConnectionStatus.DISCONNECTED,
                enabled=False,
            ),
            candidate_id=str(owner),
        )
        if replace_existing:
            await uow.repositories.resumes.add(
                ResumeDocument(
                    ResumeId("resume"),
                    owner,
                    "cv.txt",
                    "text/plain",
                    "old",
                    "object",
                    3,
                    "old",
                )
            )
        await uow.commit()
        with pytest.raises(BlockedError) as denied:
            kwargs = {
                "uow": uow,
                "storage": storage,
                "parser": parser,
                "candidate_id": owner,
                "filename": "cv.txt",
                "content_type": "text/plain",
                "data": b"updated",
            }
            if replace_existing:
                await replace_resume(**kwargs, resume_id=ResumeId("resume"))
            else:
                await upload_resume(**kwargs)
        assert denied.value.rule == "USER_DISABLED"
        parser.parse.assert_not_called()
        storage.put.assert_not_called()
