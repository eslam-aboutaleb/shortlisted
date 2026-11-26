"""Clock, ID generation and the error taxonomy."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.domain.common.clock import (
    FrozenClock,
    SeededRandomSource,
    SequentialGenerator,
    SystemClock,
    SystemRandomSource,
    UuidGenerator,
    ensure_utc,
)
from app.domain.common.errors import (
    NON_RETRYABLE,
    BlockedError,
    DomainError,
    NeedsUserActionError,
    PermanentError,
    TransientError,
    UnknownError,
)
from app.domain.common.pagination import Cursor, Page, clamp_page_size, dedupe_token

pytestmark = pytest.mark.unit


def test_system_clock_is_timezone_aware_utc() -> None:
    now = SystemClock().now()
    assert now.tzinfo is not None
    assert now.utcoffset() == UTC.utcoffset(None)


def test_frozen_clock_does_not_tick() -> None:
    clock = FrozenClock(datetime(2024, 1, 1, tzinfo=UTC))
    assert clock.now() == clock.now()


def test_frozen_clock_advances_only_when_told() -> None:
    clock = FrozenClock(datetime(2024, 1, 1, tzinfo=UTC))
    start = clock.now()
    clock.advance(days=1, hours=2)
    assert clock.now() == start.replace(day=2) + __import__("datetime").timedelta(
        hours=2
    )


def test_frozen_clock_refuses_to_move_backwards() -> None:
    clock = FrozenClock()
    with pytest.raises(ValueError):
        clock.advance(seconds=-1)


def test_frozen_clock_requires_aware_datetime() -> None:
    with pytest.raises(ValueError):
        FrozenClock(datetime(2024, 1, 1))  # noqa: DTZ001 - deliberately naive


def test_ensure_utc_coerces_both_forms() -> None:
    naive = datetime(2024, 1, 1, 12)  # noqa: DTZ001
    assert ensure_utc(naive).tzinfo is UTC
    assert ensure_utc(datetime(2024, 1, 1, 12, tzinfo=UTC)) == ensure_utc(naive)


def test_sequential_generator_is_deterministic() -> None:
    generator = SequentialGenerator("job")
    assert [generator.new_id() for _ in range(3)] == [
        "job-000001",
        "job-000002",
        "job-000003",
    ]


def test_sequential_generator_width_respected() -> None:
    assert SequentialGenerator("a", width=3).new_id() == "a-001"


def test_uuid_generator_produces_distinct_v4() -> None:
    generator = UuidGenerator()
    ids = {generator.new_id() for _ in range(100)}
    assert len(ids) == 100


def test_seeded_random_is_reproducible() -> None:
    a = [SeededRandomSource(7).random() for _ in range(5)]
    b = [SeededRandomSource(7).random() for _ in range(5)]
    assert a == b
    assert all(0.0 <= value < 1.0 for value in a)


def test_random_randint_is_inclusive() -> None:
    source = SystemRandomSource()
    values = {source.randint(1, 3) for _ in range(200)}
    assert values <= {1, 2, 3}
    assert values  # non-empty


def test_random_randint_rejects_empty_range() -> None:
    with pytest.raises(ValueError):
        SystemRandomSource().randint(5, 4)


def test_error_codes_are_stable() -> None:
    assert TransientError("x").code == "transient"
    assert PermanentError("x").code == "permanent"
    assert NeedsUserActionError("x").code == "needs_user_action"
    assert BlockedError("x").code == "blocked"
    assert UnknownError("x").code == "unknown"


def test_error_carries_details_and_rule() -> None:
    error = BlockedError("robots disallow", details={"host": "x"}, rule="robots_txt")
    assert error.details["host"] == "x"
    assert error.rule == "robots_txt"
    assert "robots disallow" in str(error)
    assert "blocked" in str(error)


def test_needs_user_action_carries_a_prompt() -> None:
    assert NeedsUserActionError("otp").prompt == "otp"
    assert (
        NeedsUserActionError("otp", prompt="Enter the code").prompt == "Enter the code"
    )


def test_user_and_policy_errors_are_never_retried() -> None:
    """Blind-retrying a CAPTCHA or a compliance refusal is a bug, not resilience."""
    assert NeedsUserActionError in NON_RETRYABLE
    assert BlockedError in NON_RETRYABLE
    assert PermanentError in NON_RETRYABLE
    assert TransientError not in NON_RETRYABLE
    assert UnknownError not in NON_RETRYABLE
    assert issubclass(TransientError, DomainError)


def test_cursor_round_trip() -> None:
    cursor = Cursor(created_at=datetime(2024, 1, 1, tzinfo=UTC), entity_id="abc")
    assert Cursor.decode(cursor.encode()) == cursor


def test_cursor_rejects_garbage() -> None:
    with pytest.raises(PermanentError):
        Cursor.decode("not-a-cursor")


def test_clamp_page_size() -> None:
    assert clamp_page_size(None) == 50
    assert clamp_page_size(10) == 10
    assert clamp_page_size(10_000) == 500
    with pytest.raises(PermanentError):
        clamp_page_size(0)


def test_page_is_iterable_and_sized() -> None:
    page = Page(items=[1, 2, 3], next_cursor="abc", has_more=True)
    assert list(page) == [1, 2, 3]
    assert len(page) == 3


def test_dedupe_token_is_stable_and_prefixed() -> None:
    assert dedupe_token("app", "a", "b") == dedupe_token("app", "a", "b")
    assert dedupe_token("app", "a", "b").startswith("app_")
    assert dedupe_token("app", "a", "b") != dedupe_token("app", "a", "c")
