"""The in-flight run registry and its shutdown behaviour (spec §31).

The registry is the process-local hold on open browser sessions. Its
one job beyond lookups is to let go of every session cleanly when the
process ends, and that is where the interesting behaviour lives: a
session that refuses to close must not strand the ones after it.
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from app.application.application.execute import StartedRun
from app.application.application.runs import RunEntry, RunRegistry
from app.domain.common.ids import ApplicationId

pytestmark = pytest.mark.unit


class RecordingSession:
    """A session that records its own close, and can be told to fail."""

    def __init__(self, *, fails: bool = False) -> None:
        self.closed = False
        self._fails = fails

    async def close(self) -> None:
        if self._fails:
            raise RuntimeError("browser already gone")
        self.closed = True


def _entry(session: RecordingSession) -> RunEntry:
    """A registry entry wrapping `session`.

    Only `run.session` is reachable on the shutdown path, so the rest of
    `StartedRun` is left unset rather than faked out field by field.
    """
    run = cast(StartedRun, _Run(session))
    return RunEntry(run=run)


class _Run:
    """The sliver of `StartedRun` that shutdown touches."""

    def __init__(self, session: RecordingSession) -> None:
        self.session = session


def _registry_with(*sessions: RecordingSession) -> tuple[RunRegistry, list[Any]]:
    registry = RunRegistry()
    for index, session in enumerate(sessions):
        registry.put(ApplicationId(f"app-{index}"), _entry(session))
    return registry, list(sessions)


# ---------------------------------------------------------------------------
# Lookup
# ---------------------------------------------------------------------------


def test_an_unknown_application_has_no_entry() -> None:
    registry = RunRegistry()

    assert registry.get(ApplicationId("missing")) is None


def test_put_then_get_returns_the_same_entry() -> None:
    registry = RunRegistry()
    entry = _entry(RecordingSession())

    registry.put(ApplicationId("app-1"), entry)

    assert registry.get(ApplicationId("app-1")) is entry


def test_put_replaces_an_existing_entry() -> None:
    """A re-prepare of the same application supersedes the old run."""
    registry = RunRegistry()
    first = _entry(RecordingSession())
    second = _entry(RecordingSession())

    registry.put(ApplicationId("app-1"), first)
    registry.put(ApplicationId("app-1"), second)

    assert registry.get(ApplicationId("app-1")) is second


def test_pop_returns_and_removes_the_entry() -> None:
    registry, _ = _registry_with(RecordingSession())

    popped = registry.pop(ApplicationId("app-0"))

    assert popped is not None
    assert registry.get(ApplicationId("app-0")) is None


def test_remove_is_pop_without_the_result() -> None:
    registry, _ = _registry_with(RecordingSession())

    registry.remove(ApplicationId("app-0"))

    assert registry.get(ApplicationId("app-0")) is None


def test_removing_an_unknown_application_is_not_an_error() -> None:
    registry = RunRegistry()

    registry.remove(ApplicationId("missing"))

    assert registry.get(ApplicationId("missing")) is None


# ---------------------------------------------------------------------------
# Shutdown
# ---------------------------------------------------------------------------


async def test_close_all_closes_every_session() -> None:
    registry, sessions = _registry_with(
        RecordingSession(), RecordingSession(), RecordingSession()
    )

    await registry.close_all()

    assert all(session.closed for session in sessions)


async def test_close_all_empties_the_registry() -> None:
    """A session that could not be closed is not resumable.

    Keeping it would let a later resume address a dead handle, so the
    registry is cleared whether or not every close succeeded.
    """
    registry, _ = _registry_with(RecordingSession(fails=True))

    await registry.close_all()

    assert registry.get(ApplicationId("app-0")) is None


async def test_one_failing_close_does_not_strand_the_others() -> None:
    """The regression this file exists for.

    `close_all` used to await each close in turn, so the first session
    that raised aborted the loop: every session after it stayed open,
    holding a page, a profile directory and a websocket for the rest of
    the process's life, and the registry was never cleared.
    """
    failing = RecordingSession(fails=True)
    after = RecordingSession()
    registry, _ = _registry_with(failing, after)

    await registry.close_all()

    assert after.closed, "a session after the failing one was never closed"


async def test_a_failing_close_does_not_propagate() -> None:
    """Shutdown must not abort because one browser misbehaved."""
    registry, _ = _registry_with(RecordingSession(fails=True))

    await registry.close_all()


async def test_close_all_on_an_empty_registry_is_a_no_op() -> None:
    registry = RunRegistry()

    await registry.close_all()

    assert registry.get(ApplicationId("app-0")) is None


@pytest.mark.parametrize("count", [1, 3])
async def test_every_session_is_attempted_exactly_once(count: int) -> None:
    closes: list[str] = []

    class CountingSession(RecordingSession):
        def __init__(self, name: str) -> None:
            super().__init__()
            self._name = name

        async def close(self) -> None:
            closes.append(self._name)
            await super().close()

    sessions = [CountingSession(f"s{index}") for index in range(count)]
    registry, _ = _registry_with(*sessions)

    await registry.close_all()

    assert closes == [f"s{index}" for index in range(count)]
