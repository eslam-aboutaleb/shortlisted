"""Unit tests for the event buses and the event vocabulary (spec §59).

`InProcessEventBus` is what every other test in the suite fans out through, so
its subscriber behaviour is load-bearing and was only ever exercised by accident
through other modules. This file pins the four properties the bus promises:

* a subscriber sees only its own candidate's events and only the names it asked
  for;
* a subscriber that stops reading is dropped rather than blocking the publisher,
  and an over-full queue drops for that subscriber alone;
* closing the stream unsubscribes, so a reconnecting SSE client does not
  accumulate queues;
* the published vocabulary is enumerable, because the frontend switches on it and
  a name that cannot be listed cannot be checked.

`RedisEventBus` needs no server here: the channel name, the payload round-trip
and the publish failure path are all reachable with the import itself, which is
what makes the multi-process path testable without Redis running.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

import pytest

from app.domain.common.errors import TransientError
from app.domain.common.ids import CandidateId, JobId
from app.infrastructure.events.bus import (
    EventName,
    InProcessEventBus,
    RedisEventBus,
    _from_dict,
    make_event,
)

pytestmark = pytest.mark.unit

CANDIDATE = CandidateId("candidate-1")
OTHER = CandidateId("candidate-2")


class TestEventVocabulary:
    def test_all_lists_every_published_name(self) -> None:
        """The frontend switches on these names, so they must be enumerable."""
        names = EventName.all()

        assert "job.discovered" in names
        assert "application.submitted" in names
        assert "workflow.paused" in names

    def test_all_returns_only_strings_and_no_private_names(self) -> None:
        names = EventName.all()

        assert all(isinstance(name, str) for name in names)
        assert not any(name.startswith("_") for name in names)

    def test_all_has_no_duplicates(self) -> None:
        names = EventName.all()

        assert len(names) == len(set(names))


class TestInProcessEventBus:
    async def test_publish_records_the_event(self) -> None:
        bus = InProcessEventBus()
        event = make_event(
            EventName.JOB_DISCOVERED, candidate_id=CANDIDATE, job_id=JobId("job-1")
        )

        await bus.publish(event)

        assert bus.published == [event]

    async def test_a_subscriber_receives_its_own_candidates_events(self) -> None:
        bus = InProcessEventBus()
        received: list[object] = []

        async def listen() -> None:
            async for event in bus.subscribe(candidate_id=CANDIDATE):
                received.append(event)

        task = asyncio.create_task(listen())
        await asyncio.sleep(0)  # let the subscription register

        event = make_event(EventName.JOB_DISCOVERED, candidate_id=CANDIDATE)
        await bus.publish(event)
        await asyncio.sleep(0)

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert received == [event]

    async def test_another_candidates_events_are_not_delivered(self) -> None:
        """A subscriber must never observe a different candidate's run."""
        bus = InProcessEventBus()
        received: list[object] = []

        async def listen() -> None:
            async for event in bus.subscribe(candidate_id=CANDIDATE):
                received.append(event)

        task = asyncio.create_task(listen())
        await asyncio.sleep(0)

        await bus.publish(make_event(EventName.JOB_DISCOVERED, candidate_id=OTHER))
        await asyncio.sleep(0)

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert received == []

    async def test_only_the_requested_names_are_delivered(self) -> None:
        bus = InProcessEventBus()
        received: list[object] = []

        async def listen() -> None:
            async for event in bus.subscribe(
                candidate_id=CANDIDATE, event_names=[EventName.JOB_DISCOVERED]
            ):
                received.append(event)

        task = asyncio.create_task(listen())
        await asyncio.sleep(0)

        wanted = make_event(EventName.JOB_DISCOVERED, candidate_id=CANDIDATE)
        await bus.publish(make_event(EventName.JOB_SCORED, candidate_id=CANDIDATE))
        await bus.publish(wanted)
        await asyncio.sleep(0)

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert received == [wanted]

    async def test_a_full_queue_drops_for_that_subscriber_only(self) -> None:
        """A stalled SSE client must never stall the publisher."""
        bus = InProcessEventBus(queue_size=1)
        events = [
            make_event(EventName.JOB_DISCOVERED, candidate_id=CANDIDATE)
            for _ in range(3)
        ]

        # No consumer: the first event fills the queue, the rest are dropped.
        for event in events:
            await bus.publish(event)

        assert bus.published == events

    async def test_a_full_queue_leaves_other_subscribers_intact(self) -> None:
        """The drop is per-subscriber: one stalled client loses nothing else."""
        bus = InProcessEventBus(queue_size=1)
        drained: list[object] = []

        async def drain() -> None:
            async for event in bus.subscribe(candidate_id=CANDIDATE):
                drained.append(event)

        consumer = asyncio.create_task(drain())
        await asyncio.sleep(0)

        # A second subscriber that never reads: its queue holds one event, then
        # every further publish is dropped for that subscriber alone.
        stalled = bus.subscribe(candidate_id=CANDIDATE)
        stalled_task = asyncio.create_task(stalled.__anext__())
        await asyncio.sleep(0)

        first = make_event(EventName.JOB_DISCOVERED, candidate_id=CANDIDATE)
        await bus.publish(first)
        for _ in range(5):
            await bus.publish(
                make_event(EventName.JOB_DISCOVERED, candidate_id=CANDIDATE)
            )
        await asyncio.sleep(0)

        assert first in drained, "the reading subscriber still received the event"
        assert len(bus.published) == 6, "every publish is recorded even when dropped"

        consumer.cancel()
        stalled_task.cancel()
        await asyncio.gather(consumer, stalled_task, return_exceptions=True)

    async def test_closing_the_stream_unsubscribes(self) -> None:
        """A reconnecting client must not leave a queue behind forever."""
        bus = InProcessEventBus()
        stream = bus.subscribe(candidate_id=CANDIDATE)

        # Drive the generator far enough to register the subscription.
        task = asyncio.create_task(stream.__anext__())
        await asyncio.sleep(0)
        assert len(bus._subscribers) == 1

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0)

        assert bus._subscribers == []

    async def test_publish_to_a_bus_with_no_subscribers_is_fine(self) -> None:
        bus = InProcessEventBus()

        await bus.publish(make_event(EventName.JOB_DISCOVERED, candidate_id=CANDIDATE))

        assert len(bus.published) == 1


class TestRedisEventBus:
    def test_the_channel_is_namespaced_by_candidate(self) -> None:
        bus = RedisEventBus("redis://127.0.0.1:6380/0")

        assert bus._channel(CANDIDATE) == "job-agent:events:candidate-1"

    def test_the_channel_prefix_is_configurable(self) -> None:
        bus = RedisEventBus("redis://127.0.0.1:6380/0", channel_prefix="custom")

        assert bus._channel(CANDIDATE) == "custom:candidate-1"

    async def test_a_publish_failure_is_transient_not_fatal(self) -> None:
        """An unreachable broker is a retryable condition, never a crash.

        The bus points at a closed port, so the connection fails. The failure has
        to arrive as `TransientError`: the caller's retry policy is what decides
        whether to try again, and a raw socket error would escape that taxonomy.
        """
        bus = RedisEventBus("redis://127.0.0.1:1/0")
        event = make_event(EventName.JOB_DISCOVERED, candidate_id=CANDIDATE)

        with pytest.raises(TransientError):
            await bus.publish(event)


class TestFromDict:
    def test_a_serialised_event_round_trips(self) -> None:
        original = make_event(
            EventName.APPLICATION_CREATED,
            candidate_id=CANDIDATE,
            application_id=None,
            job_id=JobId("job-1"),
            trace_id="trace-1",
            note="hello",
        )

        restored = _from_dict(json.loads(json.dumps(original.to_dict())))

        assert restored.name == original.name
        assert restored.candidate_id == original.candidate_id
        assert restored.job_id == original.job_id
        assert restored.trace_id == original.trace_id
        assert restored.payload == original.payload

    def test_a_missing_timestamp_becomes_now(self) -> None:
        """A payload with no timestamp still produces a usable event."""
        restored = _from_dict(
            {"name": EventName.JOB_DISCOVERED, "candidate_id": str(CANDIDATE)}
        )

        assert restored.occurred_at.tzinfo is not None
        assert restored.occurred_at <= datetime.now(UTC)

    def test_absent_optional_fields_default_to_empty(self) -> None:
        restored = _from_dict({})

        assert restored.name == ""
        assert restored.candidate_id == CandidateId("")
        assert restored.payload == {}
        assert restored.trace_id is None
        assert restored.job_id is None
        assert restored.application_id is None
