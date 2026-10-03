/**
 * SSE reconnect and backoff (sub-plan 1.5.4).
 *
 * A dropped stream is normal operation, so the hook must reconnect on its own
 * and surface the fact that data is stale rather than silently showing nothing.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, renderHook, waitFor } from "@testing-library/react";

import { useEventStream } from "@/lib/events";

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((event: MessageEvent<string>) => void) | null = null;
  onerror: (() => void) | null = null;
  closed = false;
  url: string;

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }

  close() {
    this.closed = true;
  }

  addEventListener() {}
  removeEventListener() {}

  emit(name: string, data: Record<string, unknown>) {
    this.onmessage?.(
      new MessageEvent("message", { data: JSON.stringify({ name, ...data }) }),
    );
  }

  static latest(): FakeEventSource {
    const instance = FakeEventSource.instances.at(-1);
    if (!instance) throw new Error("no EventSource was created");
    return instance;
  }
}

describe("useEventStream", () => {
  beforeEach(() => {
    FakeEventSource.instances = [];
    vi.stubGlobal("EventSource", FakeEventSource);
    vi.useFakeTimers({ shouldAdvanceTime: true });
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("opens a connection and reports open", async () => {
    const { result } = renderHook(() => useEventStream());
    await waitFor(() => expect(FakeEventSource.instances.length).toBe(1));
    act(() => FakeEventSource.latest().onopen?.());
    expect(result.current.state).toBe("open");
  });

  it("delivers events and keeps the last one", async () => {
    const received: string[] = [];
    const { result } = renderHook(() =>
      useEventStream({ onEvent: (event) => received.push(event.name) }),
    );
    await waitFor(() => expect(FakeEventSource.instances.length).toBe(1));
    act(() =>
      FakeEventSource.latest().emit("application.submitted", { candidate_id: "c" }),
    );
    expect(received).toEqual(["application.submitted"]);
    expect(result.current.lastEvent?.name).toBe("application.submitted");
  });

  it("ignores the initial connected handshake", async () => {
    const received: string[] = [];
    renderHook(() => useEventStream({ onEvent: (e) => received.push(e.name) }));
    await waitFor(() => expect(FakeEventSource.instances.length).toBe(1));
    act(() => FakeEventSource.latest().emit("connected", { candidate_id: "c" }));
    expect(received).toEqual([]);
  });

  it("survives a malformed frame without dropping the stream", async () => {
    const received: string[] = [];
    renderHook(() => useEventStream({ onEvent: (e) => received.push(e.name) }));
    await waitFor(() => expect(FakeEventSource.instances.length).toBe(1));
    const source = FakeEventSource.latest();
    act(() => {
      source.onmessage?.(new MessageEvent("message", { data: "{not json" }));
      source.emit("application.created", { candidate_id: "c" });
    });
    expect(received).toEqual(["application.created"]);
  });

  it("reconnects after the server drops the stream", async () => {
    const { result } = renderHook(() => useEventStream());
    await waitFor(() => expect(FakeEventSource.instances.length).toBe(1));
    act(() => FakeEventSource.latest().onopen?.());

    act(() => FakeEventSource.latest().onerror?.());
    expect(result.current.state).toBe("reconnecting");

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2_000);
    });
    await waitFor(() => expect(FakeEventSource.instances.length).toBe(2));
  });

  it("backs off exponentially and caps the delay", async () => {
    // Deterministic jitter so the scheduled delay is exactly computable.
    vi.spyOn(Math, "random").mockReturnValue(0.5);
    const { result } = renderHook(() =>
      useEventStream({ initialDelayMs: 100, maxDelayMs: 1_000 }),
    );
    await waitFor(() => expect(FakeEventSource.instances.length).toBe(1));

    const scheduled: number[] = [];
    for (let attempt = 0; attempt < 6; attempt += 1) {
      const before = FakeEventSource.instances.length;
      // exponential = min(initial * 2**attempt, max); jitter = exp/2 + rand*exp/2
      const exponential = Math.min(100 * 2 ** attempt, 1_000);
      scheduled.push(exponential / 2 + 0.5 * (exponential / 2));

      act(() => FakeEventSource.latest().onerror?.());
      expect(result.current.state).toBe("reconnecting");

      // Advance exactly the scheduled delay: not yet fired.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(scheduled.at(-1)! - 1);
      });
      expect(FakeEventSource.instances.length).toBe(before);

      // One more millisecond: fires.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1);
      });
      await waitFor(() =>
        expect(FakeEventSource.instances.length).toBeGreaterThan(before),
      );
    }

    // Strictly increasing until the cap, then flat.
    for (let i = 1; i < scheduled.length; i += 1) {
      expect(scheduled[i]!).toBeGreaterThanOrEqual(scheduled[i - 1]!);
    }
    expect(Math.max(...scheduled)).toBeLessThanOrEqual(1_000);
    // Capped exponential is 1000ms; jitter at 0.5 gives 1000/2 + 0.5*1000/2.
    expect(scheduled.at(-1)).toBe(750);
  });

  it("does not reconnect after unmount", async () => {
    const { unmount } = renderHook(() => useEventStream());
    await waitFor(() => expect(FakeEventSource.instances.length).toBe(1));
    unmount();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000);
    });
    expect(FakeEventSource.instances.length).toBe(1);
  });

  it("does not open a connection when disabled", () => {
    const { result } = renderHook(() => useEventStream({ enabled: false }));
    expect(FakeEventSource.instances.length).toBe(0);
    expect(result.current.state).toBe("closed");
  });
});
