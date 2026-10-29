"""Persistent client grants, re-read for every request and provider boundary."""

from dataclasses import asdict
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.application.capabilities.external import ErrorCode, ToolError
from app.application.capabilities.grants import ClientGrant, TokenIdentity
from app.infrastructure.db.models import McpClientGrant


def _record(row: McpClientGrant) -> ClientGrant:
    return ClientGrant(
        row.id,
        row.candidate_id,
        row.issuer,
        row.subject,
        row.client_id,
        frozenset(row.scopes),
        row.expires_at,
        row.revoked,
    )


class SqlGrantStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def link(
        self,
        candidate_id: str,
        identity: TokenIdentity,
        scopes: frozenset[str],
        expires_at: datetime,
    ) -> ClientGrant:
        grant = ClientGrant(
            str(uuid4()),
            candidate_id,
            identity.issuer,
            identity.subject,
            identity.client_id,
            scopes & identity.scopes,
            expires_at,
        )
        values = {**asdict(grant), "scopes": sorted(grant.scopes)}
        async with self.sessions.begin() as session:
            row = await session.scalar(
                insert(McpClientGrant)
                .values(**values)
                .on_conflict_do_update(
                    index_elements=["issuer", "subject", "client_id"],
                    set_={
                        "scopes": sorted(grant.scopes),
                        "expires_at": expires_at,
                        "revoked": False,
                    },
                    where=McpClientGrant.candidate_id == candidate_id,
                )
                .returning(McpClientGrant)
            )
            if row is None:
                raise ToolError(
                    ErrorCode.CONFLICT, "This identity is already linked to an account."
                )
            return _record(row)

    async def for_identity(self, identity: TokenIdentity) -> ClientGrant | None:
        async with self.sessions() as session:
            row = await session.scalar(
                select(McpClientGrant).where(
                    McpClientGrant.issuer == identity.issuer,
                    McpClientGrant.subject == identity.subject,
                    McpClientGrant.client_id == identity.client_id,
                )
            )
            return _record(row) if row else None

    async def get(self, candidate_id: str, grant_id: str) -> ClientGrant | None:
        async with self.sessions() as session:
            row = await session.scalar(
                select(McpClientGrant).where(
                    McpClientGrant.id == grant_id,
                    McpClientGrant.candidate_id == candidate_id,
                )
            )
            return _record(row) if row else None

    async def list(self, candidate_id: str) -> list[ClientGrant]:
        async with self.sessions() as session:
            rows = await session.scalars(
                select(McpClientGrant)
                .where(
                    McpClientGrant.candidate_id == candidate_id,
                )
                .order_by(McpClientGrant.id)
                .limit(100)
            )
            return [_record(row) for row in rows]

    async def revoke(self, candidate_id: str, grant_id: str) -> bool:
        async with self.sessions.begin() as session:
            changed = await session.scalar(
                update(McpClientGrant)
                .where(
                    McpClientGrant.id == grant_id,
                    McpClientGrant.candidate_id == candidate_id,
                )
                .values(revoked=True, expires_at=datetime.now(UTC))
                .returning(McpClientGrant.id)
            )
            return changed is not None
