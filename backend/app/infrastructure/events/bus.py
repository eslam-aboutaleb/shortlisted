"""Domain events and the in-process / Redis event buses.

Events are how the UI learns that something happened without polling, and how a
run's audit trail is written. The event `name` vocabulary is fixed here so the
frontend can subscribe by name; adding an event must not mean changing the
frontend's switch.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from typing import Any

from app.domain.common.errors import TransientError
from app.domain.common.ids import ApplicationId, CandidateId, JobId
from app.domain.ports import DomainEvent, EventBus


class EventName:
    """The spec §59 event vocabulary. Strings, not an enum, because these
    cross a wire and appear in stored audit rows."""

    JOB_DISCOVERED = "job.discovered"
    JOB_NORMALIZED = "job.normalized"
    JOB_FILTERED = "job.filtered"
    JOB_SCORED = "job.scored"
    JOB_SHORTLISTED = "job.shortlisted"
    SALARY_UNKNOWN = "job.salary_unknown"
    APPLICATION_CREATED = "application.created"
    APPLICATION_STATUS_CHANGED = "application.status_changed"
    APPLICATION_NEEDS_INPUT = "application.needs_input"
    APPLICATION_INTERRUPTED = "application.interrupted"
    APPLICATION_RESUMED = "application.resumed"
    APPLICATION_SUBMITTED = "application.submitted"
    APPLICATION_SUBMISSION_UNCERTAIN = "application.submission_uncertain"
    APPLICATION_BLOCKED = "application.blocked"
    SYSTEM_STOPPED = "system.stopped"
    DISCOVERY_RUN_STARTED = "discovery.run_started"
    DISCOVERY_RUN_COMPLETED = "discovery.run_completed"
    WORKFLOW_PAUSED = "workflow.paused"
    WORKFLOW_RESUMED = "workflow.resumed"
    WORKFLOW_FAILED = "workflow.failed"
    NOTIFICATION_SENT = "notification.sent"
    COMPLIANCE_DECISION = "compliance.decision"
    COMPLIANCE_OVERRIDE_RECORDED = "compliance.override_recorded"

    @classmethod
    def all(cls) -> tuple[str, ...]:
        return tuple(
            value
            for name, value in vars(cls).items()
            if not name.startswith("_") and isinstance(value, str)
        )


class InProcessEventBus(EventBus):
    """Fan-out to subscribers in this process.

    Used by tests and by a single-process dev run. Each subscriber gets its own
    bounded queue; a slow subscriber is dropped rather than allowed to block the
    publisher, because a stalled SSE client must not stall an application run.
    """

    def __init__(self, *, queue_size: int = 256) -> None:
        self._queue_size = queue_size
        self._subscribers: list[asyncio.Queue[DomainEvent]] = []
        self._lock = asyncio.Lock()
        self.published: list[DomainEvent] = []

    async def publish(self, event: DomainEvent) -> None:
        self.published.append(event)
        async with self._lock:
            targets = list(self._subscribers)
        for queue in targets:
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                # Drop for this subscriber only.
                continue

    async def subscribe(
        self, *, candidate_id: CandidateId, event_names: Sequence[str] | None = None
    ) -> AsyncIterator[DomainEvent]:
        queue: asyncio.Queue[DomainEvent] = asyncio.Queue(maxsize=self._queue_size)
        async with self._lock:
            self._subscribers.append(queue)
        try:
            while True:
                event = await queue.get()
                if event.candidate_id != candidate_id:
                    continue
                if event_names and event.name not in event_names:
                    continue
                yield event
        finally:
            async with self._lock:
                if queue in self._subscribers:
                    self._subscribers.remove(queue)


class RedisEventBus(EventBus):
    """Fan-out through Redis pub/sub, for the multi-process case.

    The API process subscribes; a Celery worker publishes. Both are required for
    SSE progress to work when the run happens in a worker.
    """

    def __init__(self, url: str, *, channel_prefix: str = "job-agent:events") -> None:
        self._url = url
        self._prefix = channel_prefix

    def _channel(self, candidate_id: CandidateId) -> str:
        return f"{self._prefix}:{candidate_id}"

    async def publish(self, event: DomainEvent) -> None:
        import json

        try:
            import redis.asyncio as aioredis

            client = aioredis.from_url(self._url)
            try:
                await client.publish(self._channel(event.candidate_id), json.dumps(event.to_dict()))
            finally:
                await client.aclose()
        except Exception as exc:
            raise TransientError(f"failed to publish event {event.name}") from exc

    async def subscribe(
        self, *, candidate_id: CandidateId, event_names: Sequence[str] | None = None
    ) -> AsyncIterator[DomainEvent]:
        import json

        try:
            import redis.asyncio as aioredis
        except ImportError:  # pragma: no cover - redis is a hard dependency
            raise TransientError("redis is not available") from None

        client = aioredis.from_url(self._url)
        pubsub = client.pubsub()
        try:
            await pubsub.subscribe(self._channel(candidate_id))
            async for message in pubsub.listen():
                if message.get("type") != "message":
                    continue
                raw = message.get("data")
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8", errors="replace")
                with contextlib.suppress(json.JSONDecodeError):
                    data = json.loads(raw)
                    event = _from_dict(data)
                    if event_names and event.name not in event_names:
                        continue
                    yield event
        finally:
            with contextlib.suppress(Exception):
                await pubsub.unsubscribe()
                await pubsub.aclose()  # type: ignore[no-untyped-call]
                await client.aclose()


def _from_dict(data: dict[str, Any]) -> DomainEvent:
    return DomainEvent(
        name=str(data.get("name", "")),
        occurred_at=datetime.fromisoformat(str(data.get("occurred_at")))
        if data.get("occurred_at")
        else datetime.now(UTC),
        candidate_id=CandidateId(str(data.get("candidate_id", ""))),
        payload=dict(data.get("payload") or {}),
        trace_id=data.get("trace_id"),
        application_id=data.get("application_id"),
        job_id=data.get("job_id"),
    )


def make_event(
    name: str,
    *,
    candidate_id: CandidateId,
    occurred_at: datetime | None = None,
    application_id: ApplicationId | None = None,
    job_id: JobId | None = None,
    trace_id: str | None = None,
    **payload: Any,
) -> DomainEvent:
    return DomainEvent(
        name=name,
        occurred_at=occurred_at or datetime.now(UTC),
        candidate_id=candidate_id,
        payload=payload,
        trace_id=trace_id,
        application_id=application_id,
        job_id=job_id,
    )


__all__ = ["EventName", "InProcessEventBus", "RedisEventBus", "make_event"]
