/**
 * SSE reconnect and backoff.
 *
 * A dropped stream is normal operation, so the hook must reconnect on its own
 * and surface the fact that data is stale rather than silently showing nothing.
 *
 * The stream is opened with `fetch` rather than `EventSource` - `EventSource`
 * cannot send the `X-API-Token` header, so a token-protected API would refuse
 * the connection outright - which means the double here is a `fetch` stub
 * answering with a streaming `Response`, and the frames arrive as chunks of
 * bytes that may begin or end anywhere.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, renderHook } from "@testing-library/react";

import { clearToken, saveToken } from "@/lib/auth";
import { useEventStream } from "@/lib/events";
import {
  FakeEventStream,
  connectionAttempts,
  refuseEventStreams,
  sseFrame,
  stubEventStream,
  resetEventStreams,
} from "@/test/stream";

/**
 * Let the microtask queue drain.
 *
 * Everything the hook does between "fetch answered" and "the reader has the
 * next frame" is a chain of promises, so a handful of ticks is enough - and
 * unlike a polling `waitFor` it never touches the clock, which is what keeps
 * the backoff test's millisecond boundaries meaningful under fake timers.
 */
async function settle(): Promise<void> {
  await act(async () => {
    for (let tick = 0; tick < 20; tick += 1) await Promise.resolve();
  });
}

/** A domain event frame body, as the backend writes one. */
function domainEvent(name: string, candidateId = "c"): Record<string, unknown> {
  return {
    name,
    occurred_at: "2026-10-03T09:00:00Z",
    candidate_id: candidateId,
    payload: {},
  };
}

describe("useEventStream", () => {
  beforeEach(() => {
    resetEventStreams();
    stubEventStream();
    // Not `shouldAdvanceTime`: the backoff test advances the clock to within
    // a millisecond of a scheduled retry, and an auto-advancing clock would
    // fire it early.
    vi.useFakeTimers();
  });

  afterEach(() => {
    // The credential is module state, so one test's sign-in would otherwise
    // be the next test's starting point.
    clearToken();
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("opens a connection and reports open", async () => {
    const { result } = renderHook(() => useEventStream());
    await settle();

    expect(result.current.state).toBe("open");
    const stream = FakeEventStream.latest();
    expect(stream?.url).toBe("/api/events/stream");
    expect(stream?.headers["Accept"]).toBe("text/event-stream");
  });

  it("delivers events and keeps the last one", async () => {
    const received: string[] = [];
    const { result } = renderHook(() =>
      useEventStream({ onEvent: (event) => received.push(event.name) }),
    );
    await settle();
    const stream = FakeEventStream.latest()!;

    act(() => {
      stream.emit(domainEvent("application.submitted"));
      stream.emit(domainEvent("application.created"));
    });
    await settle();

    expect(received).toEqual(["application.submitted", "application.created"]);
    expect(result.current.lastEvent?.name).toBe("application.created");
  });

  it("reassembles a frame that arrives split across chunks", async () => {
    const received: string[] = [];
    renderHook(() => useEventStream({ onEvent: (event) => received.push(event.name) }));
    await settle();
    const stream = FakeEventStream.latest()!;

    // Cut in three, with the middle cut landing inside the JSON: the hook is
    // reading a socket, not a message queue, so a frame boundary has no
    // relationship at all to a chunk boundary.
    const frame = sseFrame(domainEvent("application.resumed"));
    const first = Math.floor(frame.length / 4);
    const second = Math.floor(frame.length / 2);
    act(() => {
      stream.write(frame.slice(0, first));
      stream.write(frame.slice(first, second));
      stream.write(frame.slice(second));
    });
    await settle();

    expect(received).toEqual(["application.resumed"]);
  });

  it("ignores the initial connected handshake", async () => {
    const received: string[] = [];
    renderHook(() => useEventStream({ onEvent: (event) => received.push(event.name) }));
    await settle();
    const stream = FakeEventStream.latest()!;

    act(() => {
      stream.emit(domainEvent("connected"));
      // A comment-only heartbeat carries no data at all.
      stream.write(": heartbeat\n\n");
      stream.emit(domainEvent("application.created"));
    });
    await settle();

    expect(received).toEqual(["application.created"]);
  });

  it("survives a malformed frame without dropping the stream", async () => {
    const received: string[] = [];
    renderHook(() => useEventStream({ onEvent: (event) => received.push(event.name) }));
    await settle();
    const stream = FakeEventStream.latest()!;

    act(() => {
      stream.write("data: {not json\n\n");
      stream.emit(domainEvent("application.created"));
    });
    await settle();

    expect(received).toEqual(["application.created"]);
    // Still the one connection: a bad frame is not a dropped stream.
    expect(FakeEventStream.instances).toHaveLength(1);
  });

  it("sends the stored credential on the stream", async () => {
    saveToken("stream-token");
    renderHook(() => useEventStream());
    await settle();

    expect(FakeEventStream.latest()?.headers["X-API-Token"]).toBe("stream-token");
  });

  it("reconnects after the server drops the stream", async () => {
    const { result } = renderHook(() => useEventStream());
    await settle();
    expect(result.current.state).toBe("open");

    act(() => FakeEventStream.latest()?.drop());
    await settle();
    expect(result.current.state).toBe("reconnecting");

    // The first retry is a second away, and every tab that just reconnected
    // would stampede the API without the jitter the hook spreads it with.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2_000);
    });
    expect(FakeEventStream.instances).toHaveLength(2);
  });

  it("backs off exponentially and caps the delay", async () => {
    // Deterministic jitter so the scheduled delay is exactly computable.
    vi.spyOn(Math, "random").mockReturnValue(0.5);
    const { result } = renderHook(() =>
      useEventStream({ initialDelayMs: 100, maxDelayMs: 1_000 }),
    );
    await settle();
    // Every reconnection from here is a connection that never opens, which is
    // the one case that never resets the attempt counter - so the exponent
    // climbs exactly as it would against a server that is down.
    refuseEventStreams();
    act(() => FakeEventStream.latest()?.drop());

    const scheduled: number[] = [];
    for (let attempt = 0; attempt < 6; attempt += 1) {
      const exponential = Math.min(100 * 2 ** attempt, 1_000);
      // The hook rounds its jitter; an odd half is what the rounding bites on.
      scheduled.push(Math.round(exponential / 2 + 0.5 * (exponential / 2)));
      const before = connectionAttempts();

      // Advance to a millisecond short of the scheduled delay: not yet fired.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(scheduled.at(-1)! - 1);
      });
      expect(connectionAttempts()).toBe(before);

      // One more millisecond: it fires, and the retry after it is queued.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1);
      });
      await settle();
      expect(connectionAttempts()).toBe(before + 1);
      expect(result.current.state).toBe("reconnecting");
    }

    // Strictly increasing until the cap, then flat.
    for (let index = 1; index < scheduled.length; index += 1) {
      expect(scheduled[index]!).toBeGreaterThanOrEqual(scheduled[index - 1]!);
    }
    expect(Math.max(...scheduled)).toBeLessThanOrEqual(1_000);
    // Capped exponential is 1000ms; jitter at 0.5 gives 1000/2 + 0.5*1000/2.
    expect(scheduled.at(-1)).toBe(750);
  });

  it("does not reconnect after unmount", async () => {
    const { unmount } = renderHook(() => useEventStream());
    await settle();
    unmount();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000);
    });
    expect(FakeEventStream.instances).toHaveLength(1);
    // The reader is cancelled, so an unmounted page leaves no stream parked
    // on an open socket.
    expect(FakeEventStream.latest()?.wasCancelled).toBe(true);
  });

  it("does not open a connection when disabled", () => {
    const { result } = renderHook(() => useEventStream({ enabled: false }));
    expect(FakeEventStream.instances).toHaveLength(0);
    expect(result.current.state).toBe("closed");
  });
});
