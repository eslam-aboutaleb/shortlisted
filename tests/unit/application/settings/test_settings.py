"""Search settings use cases.

Nothing stored is the baseline, not an error: the defaults come
back with the baseline version. Every save bumps the version, and
a stale version is a conflict — never a silent overwrite.
"""

from __future__ import annotations

import pytest

from app.application.settings.use_cases import (
    BASELINE_VERSION,
    get_settings,
    update_settings,
)
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId
from app.domain.job_search.preferences import SearchPreferences
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.repositories.in_memory.settings import (
    InMemorySettingsRepository,
)
from app.infrastructure.db.uow import InMemoryUnitOfWork

pytestmark = pytest.mark.unit

CANDIDATE = CandidateId("cand-1")


async def test_get_returns_defaults_with_the_baseline_version_when_nothing_is_stored() -> (
    None
):
    async with InMemoryUnitOfWork() as uow:
        result = await get_settings(uow=uow, candidate_id=CANDIDATE)
    assert result.preferences == SearchPreferences.defaults()
    assert result.version == BASELINE_VERSION


async def test_update_stores_the_preferences_and_bumps_the_version() -> None:
    preferences = SearchPreferences(
        included_roles=("AI Backend",), locations=("Cairo",)
    )
    async with InMemoryUnitOfWork() as uow:
        first = await update_settings(
            uow=uow,
            candidate_id=CANDIDATE,
            preferences=preferences,
            expected_version=BASELINE_VERSION,
        )
        assert first.preferences == preferences
        assert first.version == BASELINE_VERSION + 1

        second = await update_settings(
            uow=uow,
            candidate_id=CANDIDATE,
            preferences=preferences,
            expected_version=first.version,
        )
        assert second.version == first.version + 1

        stored = await get_settings(uow=uow, candidate_id=CANDIDATE)
    assert stored.version == second.version
    assert stored.preferences == preferences


async def test_update_with_a_stale_version_raises_a_conflict() -> None:
    async with InMemoryUnitOfWork() as uow:
        saved = await update_settings(
            uow=uow,
            candidate_id=CANDIDATE,
            preferences=SearchPreferences(locations=("Cairo",)),
            expected_version=BASELINE_VERSION,
        )
        with pytest.raises(PermanentError) as excinfo:
            await update_settings(
                uow=uow,
                candidate_id=CANDIDATE,
                preferences=SearchPreferences.defaults(),
                expected_version=saved.version + 1,
            )
    assert excinfo.value.details["expected"] == saved.version + 1
    assert excinfo.value.details["actual"] == saved.version


async def test_update_from_the_baseline_conflicts_once_preferences_exist() -> None:
    """The baseline version is only valid until the first save."""
    async with InMemoryUnitOfWork() as uow:
        await update_settings(
            uow=uow,
            candidate_id=CANDIDATE,
            preferences=SearchPreferences(locations=("Cairo",)),
            expected_version=BASELINE_VERSION,
        )
        with pytest.raises(PermanentError) as excinfo:
            await update_settings(
                uow=uow,
                candidate_id=CANDIDATE,
                preferences=SearchPreferences.defaults(),
                expected_version=BASELINE_VERSION,
            )
    assert excinfo.value.details["actual"] == BASELINE_VERSION + 1


async def test_in_memory_repository_rejects_a_stale_update() -> None:
    """The version check lives in the repository, under the committed rows."""
    repository = InMemorySettingsRepository(MemorySession())
    assert await repository.get(CANDIDATE) is None

    version = await repository.update(
        CANDIDATE, SearchPreferences(locations=("Cairo",)), BASELINE_VERSION
    )
    assert version == BASELINE_VERSION + 1

    stored = await repository.get(CANDIDATE)
    assert stored is not None
    assert stored[1] == version
    assert stored[0] == SearchPreferences(locations=("Cairo",))

    with pytest.raises(PermanentError) as excinfo:
        await repository.update(
            CANDIDATE, SearchPreferences.defaults(), BASELINE_VERSION
        )
    assert excinfo.value.details == {"expected": BASELINE_VERSION, "actual": version}
