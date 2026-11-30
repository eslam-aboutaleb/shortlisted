"""A source query built without a choice asks for every arrangement.

`JobQuery` is what an adapter is handed. Its defaults must be the neutral
ones: a query nobody configured must not carry a remote scope the candidate
never chose, and must not ask a source for remote work only.
"""

from __future__ import annotations

import pytest

from app.domain.ports import JobQuery, RemoteScope

pytestmark = pytest.mark.unit


def test_a_query_nobody_configured_carries_no_remote_scope() -> None:
    query = JobQuery(keywords=("ai engineer",))

    assert query.remote_scope is RemoteScope.UNKNOWN


def test_a_query_nobody_configured_is_not_remote_only() -> None:
    assert JobQuery(keywords=("ai engineer",)).remote_only is False


def test_the_scope_a_caller_sets_is_kept() -> None:
    assert JobQuery(keywords=("ai engineer",), remote_scope=RemoteScope.GLOBAL).remote_scope is (
        RemoteScope.GLOBAL
    )
