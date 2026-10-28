"""Committed permission/attempt ledger independent of the browser transaction."""

from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.domain.application.authorization import SubmissionAuthorization
from app.domain.common.errors import NeedsUserActionError
from app.infrastructure.db.models import SubmissionAttemptRow, SubmissionAuthorizationRow


class SqlSubmissionAuthorizer:
    def __init__(self, engine: AsyncEngine) -> None:
        self.sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def issue(
        self, candidate: str, application: str, digest: str, now: datetime
    ) -> SubmissionAuthorization:
        grant = SubmissionAuthorization(
            str(uuid4()), candidate, application, digest, now, now + timedelta(minutes=10)
        )
        async with self.sessions.begin() as session:
            session.add(
                SubmissionAuthorizationRow(
                    id=grant.id,
                    candidate_id=candidate,
                    application_id=application,
                    snapshot_hash=digest,
                    approved_at=now,
                    expires_at=grant.expires_at,
                    revoked=False,
                )
            )
        return grant

    async def claim(
        self, grant_id: str, candidate: str, application: str, digest: str, now: datetime
    ) -> None:
        async with self.sessions.begin() as session:
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"submission-attempt:{application}"},
            )
            row = await session.get(SubmissionAuthorizationRow, grant_id, with_for_update=True)
            if row is None or row.revoked:
                raise NeedsUserActionError(
                    "Review and authorize this application before submitting."
                )
            SubmissionAuthorization(
                row.id,
                row.candidate_id,
                row.application_id,
                row.snapshot_hash,
                row.approved_at,
                row.expires_at,
            ).validate(candidate, application, digest, now)
            if await session.get(SubmissionAttemptRow, application) is not None:
                raise NeedsUserActionError(
                    "A submission was already attempted. Reconcile its employer confirmation "
                    "before any further action."
                )
            session.add(
                SubmissionAttemptRow(
                    application_id=application,
                    candidate_id=candidate,
                    authorization_id=grant_id,
                    snapshot_hash=digest,
                    attempted_at=now,
                )
            )
            row.revoked = True

    async def revoke(self, grant_id: str, candidate: str) -> None:
        async with self.sessions.begin() as session:
            row = await session.get(SubmissionAuthorizationRow, grant_id, with_for_update=True)
            if row is not None and row.candidate_id == candidate:
                row.revoked = True

    async def revoke_application(self, application: str, candidate: str) -> None:
        async with self.sessions.begin() as session:
            await session.execute(
                update(SubmissionAuthorizationRow)
                .where(
                    SubmissionAuthorizationRow.application_id == application,
                    SubmissionAuthorizationRow.candidate_id == candidate,
                )
                .values(revoked=True)
            )
