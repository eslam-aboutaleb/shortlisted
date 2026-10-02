"""Server-sent events for application progress.

SSE rather than websockets: the traffic is one-directional, it survives proxies
without an upgrade handshake, and the browser reconnects on its own. The stream
carries only progress metadata, never CV text, answer values or credentials.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator, Sequence

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from app.config.settings import get_settings
from app.domain.common.ids import DEFAULT_CANDIDATE_ID
from app.domain.ports import EventBus
from app.infrastructure.events.bus import InProcessEventBus

logger = logging.getLogger(__name__)

router = APIRouter(tags=["events"])

#: `text/event-stream` needs a charset or some clients mangle the payload.
SSE_MEDIA_TYPE = "text/event-stream"


def format_sse(event_name: str, data: dict[str, object], *, event_id: str | None = None) -> str:
    """Render one SSE frame.

    `retry:` is sent once on connect so a reconnecting client backs off
    sensibly without the frontend having to implement its own schedule.
    """
    lines: list[str] = []
    if event_id:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event_name}")
    # A newline inside `data` would end the frame, so each line is its own
    # `data:` entry; JSON has no raw newlines, but a payload could carry one.
    payload = json.dumps(data, separators=(",", ":"), default=str)
    for line in payload.split("\n"):
        lines.append(f"data: {line}")
    return "\n".join(lines) + "\n\n"


def get_event_bus(request: Request) -> EventBus:
    bus = getattr(request.app.state, "event_bus", None)
    if bus is None:
        # A missing bus must not 500 the stream: fall back to an empty in-process
        # bus so the client gets a working (if silent) connection.
        bus = InProcessEventBus()
        request.app.state.event_bus = bus
    return bus


async def event_stream(
    request: Request,
    *,
    bus: EventBus,
    heartbeat_seconds: int,
    reconnect_ms: int,
    events: Sequence[str] | None = None,
) -> AsyncIterator[str]:
    """Yield SSE frames until the client disconnects.

    Separated from the route so the streaming logic can be driven directly in a
    test. An HTTP client cannot: `ASGITransport` buffers a streaming response
    until it completes, and this generator only completes on disconnect, so a
    client-level test would hang forever.
    """
    candidate_id = DEFAULT_CANDIDATE_ID
    # Advise the client's reconnect delay before anything else.
    yield f"retry: {reconnect_ms}\n\n"
    yield format_sse("connected", {"candidate_id": str(candidate_id)})

    queue: asyncio.Queue[object] = asyncio.Queue(maxsize=256)

    async def pump() -> None:
        async for event in bus.subscribe(candidate_id=candidate_id, event_names=events):
            if not queue.full():
                queue.put_nowait(event)

    task = asyncio.create_task(pump())
    try:
        while True:
            if await request.is_disconnected():
                break
            try:
                event = await asyncio.wait_for(queue.get(), timeout=heartbeat_seconds)
            except TimeoutError:
                # A comment frame keeps intermediaries from closing an idle
                # connection, and doubles as a liveness signal.
                yield ": heartbeat\n\n"
                continue
            yield format_sse(
                event.name,  # type: ignore[attr-defined]
                event.to_dict(),  # type: ignore[attr-defined]
                event_id=getattr(event, "trace_id", None),
            )
    except asyncio.CancelledError:  # pragma: no cover - client disconnect
        raise
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


@router.get(
    "/events/stream",
    summary="Application progress stream (SSE)",
    response_class=StreamingResponse,
    responses={
        200: {
            "content": {SSE_MEDIA_TYPE: {"schema": {"type": "string"}}},
            "description": "A `text/event-stream` of domain events.",
        }
    },
)
async def stream(
    request: Request,
    events: Sequence[str] | None = Query(
        default=None, description="Event names to include. Omit for all."
    ),
) -> StreamingResponse:
    """Stream domain events for the single local candidate."""
    settings = get_settings()
    generator = event_stream(
        request,
        bus=get_event_bus(request),
        heartbeat_seconds=settings.sse.heartbeat_seconds,
        reconnect_ms=settings.sse.reconnect_ms,
        events=events,
    )
    return StreamingResponse(
        generator,
        media_type=SSE_MEDIA_TYPE,
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            # Tells nginx not to buffer the stream.
            "X-Accel-Buffering": "no",
        },
    )


__all__ = ["SSE_MEDIA_TYPE", "event_stream", "format_sse", "router"]
