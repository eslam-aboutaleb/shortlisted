"""The instant kill switch: the policy that stands in front of everything.

Two properties are the whole point of this policy, and the tests are
written to fail if either is lost:

* **The answer is live.** `is_stopped` stats the filesystem on every
  call and remembers nothing, so a STOP file that appears between two
  calls changes the answer between two calls. A test that creates the
  file mid-sequence is the only thing that can prove that; an
  `is_stopped` that answered from a field set once would pass every
  other test here.
* **A refusal is recorded.** A stopped system is exactly the case
  where nothing happens, so the event bus and the counter are what
  distinguish "refused on purpose" from "never tried". A refusal that
  is not published is a stop switch nobody can audit.

Two triggers, either one enough, and the operator's file is consulted
first: it is the one a human dropped by hand and is therefore the one
a human most wants to see named.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app.application.system.stop_policy import (
    STOP_RULE,
    TRIGGER_SETTINGS,
    TRIGGER_STOP_FILE,
    StopPolicy,
    StopState,
)
from app.config.settings import Settings, SystemSettings
from app.domain.common.clock import FrozenClock
from app.domain.common.errors import BlockedError, PermanentError
from app.domain.common.ids import ApplicationId, CandidateId, JobId
from app.infrastructure.events.bus import EventName, InProcessEventBus

pytestmark = pytest.mark.unit

CANDIDATE_ID = CandidateId("candidate-stop")
JOB_ID = JobId("33333333-3333-5333-8333-333333333333")
APPLICATION_ID = ApplicationId("44444444-4444-5444-8444-444444444444")


class CountingStopCounter:
    """The metrics counter's shape, as the policy uses it.

    A plain double rather than the Prometheus collector: the assertion is
    about how many times the policy counted a stop, not about how the
    registry renders it - that is `tests/unit/observability`'s subject.
    """

    def __init__(self) -> None:
        self.counts: list[str] = []

    def labels(self, *, trigger: str) -> Any:
        self.counts.append(trigger)
        return self

    def inc(self, amount: float = 1) -> None:
        return None


@pytest.fixture
def stop_file(tmp_path: Path) -> Path:
    return tmp_path / "STOP"


@pytest.fixture
def stop_state_file(tmp_path: Path) -> Path:
    return tmp_path / "state" / "stop.json"


def _policy(stop_file: Path, stop_state_file: Path) -> StopPolicy:
    return StopPolicy(stop_file=str(stop_file), stop_state_file=str(stop_state_file))


def _arm(path: Path) -> None:
    """Drop a stop file, the way an operator's `touch` lands it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()


# ---------------------------------------------------------------------------
# The read
# ---------------------------------------------------------------------------


def test_neither_trigger_present_means_running(
    stop_file: Path, stop_state_file: Path
) -> None:
    assert _policy(stop_file, stop_state_file).is_stopped(CANDIDATE_ID) is None


def test_the_stop_file_stops_the_system(stop_file: Path, stop_state_file: Path) -> None:
    stop_file.touch()
    assert _policy(stop_file, stop_state_file).is_stopped(CANDIDATE_ID) == StopState(
        TRIGGER_STOP_FILE
    )


def test_the_settings_toggle_stops_the_system(
    stop_file: Path, stop_state_file: Path
) -> None:
    stop_state_file.parent.mkdir(parents=True)
    stop_state_file.touch()
    assert _policy(stop_file, stop_state_file).is_stopped(CANDIDATE_ID) == StopState(
        TRIGGER_SETTINGS
    )


def test_the_operators_file_is_named_first_when_both_are_present(
    stop_file: Path,
    stop_state_file: Path,
) -> None:
    stop_file.touch()
    stop_state_file.parent.mkdir(parents=True)
    stop_state_file.touch()
    # The file a human dropped by hand is the one the audit should name.
    assert _policy(stop_file, stop_state_file).is_stopped(CANDIDATE_ID) == StopState(
        TRIGGER_STOP_FILE
    )


def test_an_unconfigured_policy_stops_nobody() -> None:
    """A deployment that configures neither path is running, not blocked."""
    assert StopPolicy().is_stopped(CANDIDATE_ID) is None


def test_a_configured_custom_path_is_the_path_that_is_checked(
    tmp_path: Path,
) -> None:
    """The deployment's own path, not one this module picked.

    Two policies over two different paths: arming one must not stop the
    other, or a policy that consulted a hard-coded path would answer from a
    file the operator never dropped and a deployment's own switch would be
    ignored in favour of another's.
    """
    first = tmp_path / "one" / "STOP"
    second = tmp_path / "two" / "STOP"
    state = tmp_path / "state" / "stop.json"

    _arm(first)

    assert _policy(first, state).is_stopped(CANDIDATE_ID) == StopState(
        TRIGGER_STOP_FILE
    )
    assert _policy(second, state).is_stopped(CANDIDATE_ID) is None


def test_the_default_settings_leave_the_operators_switch_unconfigured() -> None:
    """Behaviour unchanged by default: an empty path is an absent trigger.

    The other trigger is the settings-page toggle, which is off until
    somebody turns it on, so a deployment that configures nothing runs
    exactly as it did before the switch existed.
    """
    assert Settings().system.stop_file == ""
    assert StopPolicy.from_settings(Settings()).stop_file == ""


def test_the_paths_come_from_settings() -> None:
    """The root settings object, exactly as the worker and the API build one."""
    settings = Settings(
        system=SystemSettings(
            stop_file="/tmp/some-stop-file", stop_state_file="/tmp/some-toggle"
        )
    )
    policy = StopPolicy.from_settings(settings)
    assert policy.stop_file == "/tmp/some-stop-file"
    assert policy.stop_state_file == "/tmp/some-toggle"


def test_a_stop_file_that_appears_mid_sequence_stops_the_next_attempt(
    stop_file: Path,
    stop_state_file: Path,
) -> None:
    """The freshness property: the second call answers differently.

    This is the test a cached decision fails. A policy that computed its
    answer once - in a field, a cached key, an approval-time snapshot -
    would answer `None` to both calls and let the second attempt through.
    """
    policy = _policy(stop_file, stop_state_file)
    assert policy.is_stopped(CANDIDATE_ID) is None, (
        "nothing is stopping the attempt yet"
    )

    stop_file.touch()  # the operator's `touch`, landing between the two calls

    assert policy.is_stopped(CANDIDATE_ID) == StopState(TRIGGER_STOP_FILE)


def test_a_toggle_cleared_mid_sequence_lets_the_next_attempt_through(
    stop_file: Path,
    stop_state_file: Path,
) -> None:
    """And the other direction: a stop is not sticky once it is lifted."""
    policy = _policy(stop_file, stop_state_file)
    stop_state_file.parent.mkdir(parents=True)
    stop_state_file.touch()
    assert policy.is_stopped(CANDIDATE_ID) == StopState(TRIGGER_SETTINGS)

    stop_state_file.unlink()

    assert policy.is_stopped(CANDIDATE_ID) is None


def test_the_answer_follows_the_filesystem_across_many_calls(
    stop_file: Path,
    stop_state_file: Path,
) -> None:
    """The same policy object, asked repeatedly, answers from the disk.

    An instance that remembered its first answer - "running" in particular,
    which is the answer a deployment spends almost all of its life giving -
    would answer `None` to every later call and a stop thrown minutes
    afterwards would be invisible for the life of the process. This is the
    test that fails for it, whichever direction the remembered answer went.
    """
    policy = _policy(stop_file, stop_state_file)
    answers: list[StopState | None] = []
    for _ in range(3):
        answers.append(policy.is_stopped(CANDIDATE_ID))
        _arm(stop_file)
        answers.append(policy.is_stopped(CANDIDATE_ID))
        stop_file.unlink()

    assert answers == [None, StopState(TRIGGER_STOP_FILE)] * 3


# ---------------------------------------------------------------------------
# The refusal
# ---------------------------------------------------------------------------


async def test_running_means_nothing_is_raised_and_nothing_is_recorded(
    stop_file: Path,
    stop_state_file: Path,
) -> None:
    bus = InProcessEventBus()
    counter = CountingStopCounter()

    state = await _policy(stop_file, stop_state_file).refuse_if_stopped(
        candidate_id=CANDIDATE_ID,
        clock=FrozenClock(),
        events=bus,
        counter=counter,
    )

    assert state is None
    assert bus.published == []
    assert counter.counts == []


async def test_a_stop_refuses_with_its_rule_and_names_its_trigger(
    stop_file: Path,
    stop_state_file: Path,
) -> None:
    _arm(stop_file)
    with pytest.raises(BlockedError) as raised:
        await _policy(stop_file, stop_state_file).refuse_if_stopped(
            candidate_id=CANDIDATE_ID,
            clock=FrozenClock(),
        )
    assert raised.value.rule == STOP_RULE
    # The rule is what the error middleware puts on the problem body, and
    # the trigger is what the UI says ("an operator stopped this" vs
    # "you stopped this").
    assert raised.value.details["trigger"] == TRIGGER_STOP_FILE


async def test_a_refusal_is_published_before_it_is_raised(
    stop_file: Path,
    stop_state_file: Path,
) -> None:
    """The audit line for a thing that did not happen."""
    _arm(stop_file)
    bus = InProcessEventBus()
    clock = FrozenClock()

    with pytest.raises(BlockedError):
        await _policy(stop_file, stop_state_file).refuse_if_stopped(
            candidate_id=CANDIDATE_ID,
            clock=clock,
            events=bus,
            trace_id="trace-stop",
            application_id=APPLICATION_ID,
            job_id=JOB_ID,
        )

    (event,) = bus.published
    assert event.name == EventName.SYSTEM_STOPPED
    assert event.payload == {"trigger": TRIGGER_STOP_FILE}
    assert event.candidate_id == CANDIDATE_ID
    assert event.trace_id == "trace-stop"
    assert event.application_id == APPLICATION_ID
    assert event.job_id == JOB_ID
    assert event.occurred_at == clock.now()


async def test_the_refused_attempt_is_counted_once_under_its_trigger(
    stop_file: Path,
    stop_state_file: Path,
) -> None:
    _arm(stop_state_file)
    counter = CountingStopCounter()

    with pytest.raises(BlockedError):
        await _policy(stop_file, stop_state_file).refuse_if_stopped(
            candidate_id=CANDIDATE_ID,
            clock=FrozenClock(),
            counter=counter,
        )

    assert counter.counts == [TRIGGER_SETTINGS]


async def test_a_refusal_survives_without_a_bus_or_a_counter(
    stop_file: Path,
    stop_state_file: Path,
) -> None:
    """The refusal is not the bus's job: no bus still means no attempt."""
    _arm(stop_file)
    with pytest.raises(BlockedError):
        await _policy(stop_file, stop_state_file).refuse_if_stopped(
            candidate_id=CANDIDATE_ID,
            clock=FrozenClock(),
        )


def test_the_stop_event_name_is_in_the_documented_vocabulary() -> None:
    """The frontend subscribes by name, so the name is a published contract."""
    assert EventName.SYSTEM_STOPPED == "system.stopped"
    assert EventName.SYSTEM_STOPPED in EventName.all()


# ---------------------------------------------------------------------------
# The toggle's persistence
# ---------------------------------------------------------------------------


def test_the_toggle_persists_by_existence_and_survives_a_round_trip(
    stop_file: Path,
    stop_state_file: Path,
) -> None:
    policy = _policy(stop_file, stop_state_file)
    assert policy.is_stopped(CANDIDATE_ID) is None

    policy.set_persisted(True)

    assert stop_state_file.exists()
    assert policy.is_stopped(CANDIDATE_ID) == StopState(TRIGGER_SETTINGS)


def test_clearing_the_toggle_takes_the_file_away(
    stop_file: Path,
    stop_state_file: Path,
) -> None:
    policy = _policy(stop_file, stop_state_file)
    policy.set_persisted(True)

    policy.set_persisted(False)

    assert not stop_state_file.exists()
    assert policy.is_stopped(CANDIDATE_ID) is None


def test_clearing_an_already_cleared_toggle_is_not_an_error(
    stop_file: Path,
    stop_state_file: Path,
) -> None:
    policy = _policy(stop_file, stop_state_file)
    policy.set_persisted(False)  # never set in the first place
    policy.set_persisted(False)


def test_a_toggle_cannot_clear_the_operators_file(
    stop_file: Path,
    stop_state_file: Path,
) -> None:
    """Turning the page's switch off does not unstop an operator's stop."""
    stop_file.touch()
    policy = _policy(stop_file, stop_state_file)
    policy.set_persisted(False)
    assert policy.is_stopped(CANDIDATE_ID) == StopState(TRIGGER_STOP_FILE)


def test_an_unconfigured_toggle_refuses_rather_than_silently_doing_nothing() -> None:
    """No state file path means the toggle cannot be persisted - and must say so.

    A deployment that configured nothing would otherwise accept the write,
    answer "stopped", and be running again after the next restart.
    """
    policy = StopPolicy(stop_file="/tmp/unused-stop-file")
    with pytest.raises(PermanentError) as raised:
        policy.set_persisted(True)
    assert raised.value.details["setting"] == "APP_SYSTEM__STOP_STATE_FILE"
