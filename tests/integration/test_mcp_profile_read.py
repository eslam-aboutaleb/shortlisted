"""Profile pagination is bounded in SQL and never selects contact or CV free text."""

from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.application.capabilities.external import ErrorCode, ToolError
from app.application.capabilities.reads import get_external_profile
from app.domain.common.ids import CandidateId
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.models import CareerFact
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork

pytestmark = pytest.mark.integration


async def test_profile_only_returns_owned_approved_evidenced_references(settings):
    owner, other = CandidateId(str(uuid4())), CandidateId(str(uuid4()))
    engine = build_engine(settings)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    identities = [uuid4() for _ in range(6)]
    try:
        async with sessions.begin() as session:
            for index, identity in enumerate(identities):
                session.add(
                    CareerFact(
                        id=identity,
                        candidate_id=other if index == 5 else owner,
                        category="skill",
                        title="private@example.test",
                        description="Private phone and entire CV text",
                        allowed_for_application=index != 2,
                        evidence=None
                        if index == 4
                        else ([{"text": "private evidence"}] if index != 3 else []),
                    )
                )

        def factory():
            return SqlAlchemyUnitOfWork(engine=engine)

        first = await get_external_profile(uow=factory(), candidate_id=owner, limit=1)
        assert first["has_more"] is True and first["next_cursor"]
        second = await get_external_profile(
            uow=factory(),
            candidate_id=owner,
            limit=1,
            cursor=first["next_cursor"],
        )
        assert second["has_more"] is False and second["next_cursor"] is None
        facts = first["facts"] + second["facts"]
        assert {fact["id"] for fact in facts} == {
            str(value) for value in identities[:2]
        }
        assert all(set(fact) == {"id", "category"} for fact in facts)
        assert "private" not in str(facts).lower()
        with pytest.raises(ToolError) as foreign:
            await get_external_profile(
                uow=factory(), candidate_id=other, cursor=first["next_cursor"]
            )
        assert foreign.value.code is ErrorCode.INVALID_ARGUMENTS
        empty = await get_external_profile(
            uow=factory(), candidate_id=CandidateId(str(uuid4()))
        )
        assert empty["facts"] == [] and not empty["has_more"]
    finally:
        await engine.dispose()
