import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.domain.common.errors import NeedsUserActionError
from app.infrastructure.application.submission_authorization import (
    SqlSubmissionAuthorizer,
)
from app.infrastructure.db.engine import build_engine

pytestmark = pytest.mark.integration


@pytest.fixture
async def authorizer(settings):
    engine = build_engine(settings)
    yield SqlSubmissionAuthorizer(engine)
    await engine.dispose()


async def test_grant_cannot_be_reused_for_other_candidate_application_or_values(
    authorizer,
):
    now = datetime.now(UTC)
    candidate, application = str(uuid4()), str(uuid4())
    grant = await authorizer.issue(candidate, application, "hash", now)
    for args in [
        ("other", application, "hash"),
        (candidate, "other", "hash"),
        (candidate, application, "changed"),
    ]:
        with pytest.raises(NeedsUserActionError):
            await authorizer.claim(grant.id, *args, now)
    await authorizer.claim(grant.id, candidate, application, "hash", now)
    with pytest.raises(NeedsUserActionError):
        await authorizer.claim(grant.id, candidate, application, "hash", now)


async def test_two_workers_and_two_grants_allow_one_durable_attempt(authorizer):
    now = datetime.now(UTC)
    candidate, application = str(uuid4()), str(uuid4())
    grants = [
        await authorizer.issue(candidate, application, "hash", now) for _ in range(2)
    ]
    calls = []

    async def attempt(grant):
        await authorizer.claim(grant.id, candidate, application, "hash", now)
        calls.append("fake employer click")

    results = await asyncio.gather(
        *(attempt(grant) for grant in grants), return_exceptions=True
    )
    assert len(calls) == 1
    assert sum(isinstance(result, NeedsUserActionError) for result in results) == 1


async def test_expiry_and_revocation_block_before_click(authorizer):
    now = datetime.now(UTC)
    candidate, application = str(uuid4()), str(uuid4())
    expired = await authorizer.issue(
        candidate, application, "hash", now - timedelta(hours=1)
    )
    revoked = await authorizer.issue(candidate, application, "hash", now)
    await authorizer.revoke(revoked.id, candidate)
    for grant in (expired, revoked):
        with pytest.raises(NeedsUserActionError):
            await authorizer.claim(grant.id, candidate, application, "hash", now)


async def test_another_candidate_cannot_revoke_a_grant(authorizer):
    now = datetime.now(UTC)
    candidate, application = str(uuid4()), str(uuid4())
    grant = await authorizer.issue(candidate, application, "hash", now)
    await authorizer.revoke(grant.id, "other")
    await authorizer.claim(grant.id, candidate, application, "hash", now)
