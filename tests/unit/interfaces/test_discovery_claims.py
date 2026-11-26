"""A search completing between the row read and claim must still replay."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.domain.common.ids import CandidateId
from app.interfaces.api.routers.discovery import _RunRegistry

pytestmark = pytest.mark.unit


def test_completed_search_keeps_its_claim_across_a_stale_database_read():
    now = datetime.now(UTC)
    registry = _RunRegistry()
    owner = CandidateId("owner")
    first = registry.claim(owner, "key", now=now)
    # A second request has just read no row. The first now commits and
    # completes before that second request reaches the process claim.
    first.completed(
        SimpleNamespace(discovered=1, duplicates=0, filtered_out=0, scored=0), now=now
    )
    assert registry.claim(owner, "key", now=now) is None
    assert registry.get(owner, "key") is first
    assert registry.claim(CandidateId("another"), "key", now=now) is not None


def test_failed_uncommitted_search_can_be_retried_with_the_same_key():
    now = datetime.now(UTC)
    registry = _RunRegistry()
    owner = CandidateId("owner")
    first = registry.claim(owner, "key", now=now)
    first.failed("source unavailable", now=now)
    retried = registry.claim(owner, "key", now=now)
    assert retried is not None and retried is not first
    assert retried.in_progress
