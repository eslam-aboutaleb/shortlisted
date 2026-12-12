"""The compact parsing cache binds the SQL profile to exact CV bytes."""

from dataclasses import replace
from uuid import uuid4

import pytest

from app.application.candidate.host_parse import prepare_cv_parse, record_cv_parse
from app.domain.candidate.career import ResumeDocument
from app.domain.common.ids import CandidateId, ResumeId
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork

pytestmark = pytest.mark.integration


async def test_sql_parsing_receipt_replay_and_replacement(settings):
    engine = build_engine(settings)
    owner = CandidateId(str(uuid4()))
    resume_id = ResumeId(str(uuid4()))
    doc = ResumeDocument(
        id=resume_id,
        candidate_id=owner,
        filename="cv.pdf",
        content_type="application/pdf",
        content_hash=str(uuid4()),
        storage_object_id=str(uuid4()),
        size_bytes=50,
        text="Ada Example\nada@example.test\nPython FastAPI\n",
    )
    try:
        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            await uow.repositories.resumes.add(doc)
            await uow.commit()
        for _ in range(2):
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                await record_cv_parse(
                    uow,
                    owner,
                    resume_id,
                    content_hash=doc.content_hash,
                    fields={},
                    facts=[{"category": "skill", "line_ids": [2]}],
                )
        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            task = await prepare_cv_parse(uow, owner, resume_id)
            assert task["already_parsed"] and "lines" not in task
            facts = await uow.repositories.career_facts.list_for_candidate(candidate_id=owner)
            assert len(facts) == 1
            await uow.repositories.resumes.update(replace(doc, content_hash="changed"))
            await uow.commit()
        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            task = await prepare_cv_parse(uow, owner, resume_id)
            assert not task["already_parsed"] and task["content_hash"] == "changed"
    finally:
        await engine.dispose()
