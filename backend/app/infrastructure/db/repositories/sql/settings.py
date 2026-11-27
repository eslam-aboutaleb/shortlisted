"""SQL search settings store: the version check lives in the UPDATE."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId
from app.domain.job_search.preferences import SearchPreferences
from app.infrastructure.db.models import Setting as SettingModel
from app.infrastructure.db.repositories.in_memory.settings import (
    BASELINE_VERSION,
    SETTINGS_KEY,
)


class SqlSettingsRepository:
    """Postgres-backed search preferences store."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, candidate_id: CandidateId) -> tuple[SearchPreferences, int] | None:
        row = (
            await self._session.execute(
                select(SettingModel)
                .where(
                    SettingModel.candidate_id == str(candidate_id),
                    SettingModel.key == SETTINGS_KEY,
                )
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        return SearchPreferences.from_dict(row.value), int(row.version)

    async def update(
        self,
        candidate_id: CandidateId,
        preferences: SearchPreferences,
        expected_version: int,
    ) -> int:
        """Replace the stored preferences, returning the new version.

        The version check is part of the UPDATE statement itself, so a
        stale write affects zero rows and is detected without a
        read-then-write race. RETURNING yields the new version of
        the row that was updated, or nothing when the WHERE clause
        did not match.
        """
        result = await self._session.execute(
            update(SettingModel)
            .where(
                SettingModel.candidate_id == str(candidate_id),
                SettingModel.key == SETTINGS_KEY,
                SettingModel.version == expected_version,
            )
            .values(value=preferences.to_dict(), version=SettingModel.version + 1)
            .returning(SettingModel.version)
        )
        new_version = result.scalar_one_or_none()
        if new_version is not None:
            return int(new_version)
        # Zero rows: either nothing is stored yet, or the stored version
        # is stale. One read tells the two apart; the write itself could
        # not have raced, because its check was atomic.
        stored = (
            await self._session.execute(
                select(SettingModel.version).where(
                    SettingModel.candidate_id == str(candidate_id),
                    SettingModel.key == SETTINGS_KEY,
                )
            )
        ).scalar_one_or_none()
        if stored is None:
            if expected_version != BASELINE_VERSION:
                raise _conflict(expected_version, BASELINE_VERSION)
            self._session.add(
                SettingModel(
                    candidate_id=str(candidate_id),
                    key=SETTINGS_KEY,
                    value=preferences.to_dict(),
                    version=BASELINE_VERSION + 1,
                )
            )
            return BASELINE_VERSION + 1
        raise _conflict(expected_version, int(stored))

    async def get_blob(self, owner: str, key: str) -> dict[str, Any] | None:
        """A JSON document stored under (owner, key), or None."""
        row = (
            await self._session.execute(
                select(SettingModel)
                .where(SettingModel.candidate_id == owner, SettingModel.key == key)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        return dict(row.value) if row is not None else None

    async def put_blob(self, owner: str, key: str, value: dict[str, Any]) -> None:
        row = (
            await self._session.execute(
                select(SettingModel).where(
                    SettingModel.candidate_id == owner, SettingModel.key == key
                )
            )
        ).scalar_one_or_none()
        if row is None:
            self._session.add(SettingModel(candidate_id=owner, key=key, value=value, version=1))
        else:
            row.value = value
            row.version = int(row.version) + 1
        await self._session.flush()


def _conflict(expected_version: int, actual_version: int) -> PermanentError:
    return PermanentError(
        "search preferences were modified by another writer",
        details={"expected": expected_version, "actual": actual_version},
    )


__all__ = ["SqlSettingsRepository"]
