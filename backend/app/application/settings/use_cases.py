"""Search settings use cases (sub-plan 2.5.2, spec §56).

Read and replace the candidate's persisted search preferences.
The preferences are a domain value object, so every field
validation happens in the domain; these use cases own only
the transaction and the version.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.domain.common.ids import CandidateId
from app.domain.job_search.preferences import SearchPreferences
from app.domain.ports import UnitOfWork

#: Version reported for the never-persisted baseline configuration.
#: The persistence layer treats a missing settings row as this
#: version, and the first save stores `BASELINE_VERSION + 1` (the
#: column default), so every save — including the first — bumps the
#: version and two concurrent first writes cannot both win.
BASELINE_VERSION = 0


@dataclass(frozen=True, slots=True)
class SettingsResult:
    preferences: SearchPreferences
    #: The version these preferences are stored at.
    version: int


async def get_settings(*, uow: UnitOfWork, candidate_id: CandidateId) -> SettingsResult:
    """The candidate's search preferences and their version.

    Nothing stored is a normal outcome, not an error: the safe
    defaults come back with the baseline version, so a client can
    PATCH them like any other state.
    """
    stored = await uow.repositories.settings.get(candidate_id)
    if stored is None:
        return SettingsResult(preferences=SearchPreferences.defaults(), version=BASELINE_VERSION)
    preferences, version = stored
    return SettingsResult(preferences=preferences, version=version)


async def update_settings(
    *,
    uow: UnitOfWork,
    candidate_id: CandidateId,
    preferences: SearchPreferences,
    expected_version: int,
) -> SettingsResult:
    """Replace the search preferences under an optimistic version check.

    A stale `expected_version` raises `PermanentError` with the
    expected and actual versions in its details; the HTTP layer maps
    that conflict to 409 so the client can re-read and retry.
    """
    version = await uow.repositories.settings.update(candidate_id, preferences, expected_version)
    await uow.commit()
    return SettingsResult(preferences=preferences, version=version)


__all__ = [
    "BASELINE_VERSION",
    "SettingsResult",
    "get_settings",
    "update_settings",
]
