"""In-memory search settings store, with an atomic version check."""

from __future__ import annotations

from typing import Any

from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId
from app.domain.job_search.preferences import SearchPreferences
from app.infrastructure.db.repositories.in_memory._base import MemoryRepository

#: The key a candidate's search preferences are stored under.
#: Shared with the SQL repository.
SETTINGS_KEY = "search_preferences"

#: Version of the never-persisted baseline configuration. The first
#: save stores `BASELINE_VERSION + 1`; every later save increments.
#: Must match `app.application.settings.use_cases.BASELINE_VERSION`.
BASELINE_VERSION = 0


class InMemorySettingsRepository(MemoryRepository):
    table = "settings"

    async def get(self, candidate_id: CandidateId) -> tuple[SearchPreferences, int] | None:
        """The stored preferences and their version, or None if never saved."""
        row = await self._find(candidate_id=str(candidate_id), key=SETTINGS_KEY)
        if row is None:
            return None
        return SearchPreferences.from_dict(row["value"]), int(row["version"])

    async def update(
        self,
        candidate_id: CandidateId,
        preferences: SearchPreferences,
        expected_version: int,
    ) -> int:
        """Replace the stored preferences, returning the new version.

        The check and the write both happen over the session's committed
        rows with no await between them, so a stale write cannot land:
        this is the in-memory stand-in for the SQL compare-and-set.
        """
        rows = self._session.committed.setdefault(self.table, [])
        for index, row in enumerate(rows):
            if row.get("candidate_id") != str(candidate_id) or row.get("key") != SETTINGS_KEY:
                continue
            actual = int(row.get("version", BASELINE_VERSION))
            if actual != expected_version:
                raise _conflict(expected_version, actual)
            new_version = actual + 1
            rows[index] = {**row, "value": preferences.to_dict(), "version": new_version}
            return new_version
        if expected_version != BASELINE_VERSION:
            raise _conflict(expected_version, BASELINE_VERSION)
        rows.append(
            {
                "candidate_id": str(candidate_id),
                "key": SETTINGS_KEY,
                "value": preferences.to_dict(),
                "version": BASELINE_VERSION + 1,
            }
        )
        return BASELINE_VERSION + 1

    async def get_blob(self, owner: str, key: str) -> dict[str, Any] | None:
        row = await self._find(candidate_id=owner, key=key)
        return dict(row["value"]) if row is not None else None

    async def put_blob(self, owner: str, key: str, value: dict[str, Any]) -> None:
        rows = self._session.committed.setdefault(self.table, [])
        for index, row in enumerate(rows):
            if row.get("candidate_id") == owner and row.get("key") == key:
                rows[index] = {**row, "value": dict(value), "version": int(row["version"]) + 1}
                return
        rows.append({"candidate_id": owner, "key": key, "value": dict(value), "version": 1})


def _conflict(expected_version: int, actual_version: int) -> PermanentError:
    return PermanentError(
        "search preferences were modified by another writer",
        details={"expected": expected_version, "actual": actual_version},
    )


__all__ = ["BASELINE_VERSION", "SETTINGS_KEY", "InMemorySettingsRepository"]
