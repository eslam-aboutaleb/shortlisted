"""Atomic fixed-window limits shared by hosted API processes."""

import time

from sqlalchemy import case, or_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.infrastructure.db.models import McpRequestWindow as Window


class SqlMcpLimits:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def consume(self, candidate_id: str, limit: int) -> bool:
        window = int(time.time()) // 60
        async with self.sessions.begin() as session:
            changed = await session.scalar(
                insert(Window)
                .values(candidate_id=candidate_id, window=window, requests=1)
                .on_conflict_do_update(
                    index_elements=["candidate_id"],
                    set_={
                        "window": window,
                        "requests": case(
                            (Window.window != window, 1),
                            else_=Window.requests + 1,
                        ),
                    },
                    where=or_(Window.window != window, Window.requests < limit),
                )
                .returning(Window.candidate_id)
            )
            return changed is not None
