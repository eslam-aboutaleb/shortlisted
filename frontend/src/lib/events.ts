/**
 * SSE subscription with reconnect and exponential backoff.
 *
 * Application progress arrives over `/api/events/stream`. The stream can drop
 * for ordinary reasons - a laptop sleep, a proxy timeout, an API restart - so
 * reconnect is normal operation rather than an error path. The UI says
 * "reconnecting" instead of pretending the data is live.
 *
 * The stream is opened with `fetch` and read as a `ReadableStream` because
 * `EventSource` cannot send a header of any kind: on a token-protected API
 * the connection would be refused outright rather than degraded. Parsing the
 * frames by hand costs this hook the reconnect logic it already owned, so
 * what a page sees is unchanged - only the transport moved.
 *
 * Backoff is capped and jittered: without jitter, every open tab retries in
 * lockstep and stampedes the API on restart.
 */

import { useCallback, useEffect, useRef, useState } from "react";

import { endSession } from "@/lib/auth";
import { API_BASE, streamHeaders } from "@/lib/api";

export type ConnectionState = "connecting" | "open" | "reconnecting" | "closed";

/**
 * The domain events the app reacts to. The optional fields are the ones the
 * stream may omit, and unknown event names are delivered rather than dropped,
 * so an added backend event does not need a matching frontend change to
 * arrive.
 */
export interface DomainEvent {
  name: string;
  occurred_at: string;
  candidate_id: string;
  payload: Record<string, unknown>;
  trace_id?: string | null;
  application_id?: string | null;
  job_id?: string | null;
  [key: string]: unknown;
}

type EventHandler = (event: DomainEvent) => void;

export interface UseEventStreamOptions {
  events?: string[];
  initialDelayMs?: number;
  maxDelayMs?: number;
  onEvent?: EventHandler;
  enabled?: boolean;
}

const DEFAULTS = {
  initialDelayMs: 1_000,
  maxDelayMs: 30_000,
} as const;

/** The joined `data:` lines of one SSE frame: its payload, or nothing. */
function frameData(block: string): string {
  return block
    .split(/\r?\n/)
    .filter((line) => line.startsWith("data:"))
    .map((line) => line.slice(5).trimStart())
    .join("\n");
}

export function useEventStream(options: UseEventStreamOptions = {}) {
  const {
    events,
    initialDelayMs = DEFAULTS.initialDelayMs,
    maxDelayMs = DEFAULTS.maxDelayMs,
    onEvent,
    enabled = true,
  } = options;

  const [state, setState] = useState<ConnectionState>("connecting");
  const [lastEvent, setLastEvent] = useState<DomainEvent | null>(null);
  const [attempt, setAttempt] = useState(0);

  // Kept in refs so a new callback identity or event filter does not tear
  // down and rebuild the connection on every render.
  const handler = useRef<EventHandler | undefined>(onEvent);
  handler.current = onEvent;
  const filter = useRef<string[] | undefined>(events);
  filter.current = events;

  const readerRef = useRef<ReadableStreamDefaultReader<Uint8Array> | null>(null);
  // `connect` and `scheduleReconnect` point at each other. A ref breaks that
  // cycle without either closure capturing a stale copy of the other.
  const connectRef = useRef<() => void>(() => {});
  const retryTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const attemptRef = useRef(0);
  // Not an AbortSignal: the effect cleanup is the only cancellation there is,
  // and every long-lived read polls it before it touches React state.
  const closedByUs = useRef(false);

  const clearRetry = useCallback(() => {
    if (retryTimer.current !== null) {
      clearTimeout(retryTimer.current);
      retryTimer.current = null;
    }
  }, []);

  const scheduleReconnect = useCallback(() => {
    if (closedByUs.current) return;
    const next = attemptRef.current;
    attemptRef.current = next + 1;
    setAttempt(next + 1);
    setState("reconnecting");

    const exponential = Math.min(initialDelayMs * 2 ** next, maxDelayMs);
    // Full jitter: spread the retries out so many clients do not reconnect
    // together and stampede the API.
    const delay = Math.round(exponential / 2 + Math.random() * (exponential / 2));

    retryTimer.current = setTimeout(() => {
      connectRef.current();
    }, delay);
  }, [initialDelayMs, maxDelayMs]);

  const dispatch = useCallback((data: string) => {
    let parsed: DomainEvent;
    try {
      parsed = JSON.parse(data) as DomainEvent;
    } catch {
      // A malformed frame must not drop the stream; the next one may be fine.
      return;
    }
    // The server's greeting. The comment-only heartbeat frames carry no data
    // at all and never reach here.
    if (parsed.name === "connected") return;
    setLastEvent(parsed);
    handler.current?.(parsed);
  }, []);

  const connect = useCallback(() => {
    if (closedByUs.current) return;
    const names = filter.current;
    const url = names?.length
      ? `${API_BASE}/events/stream?events=${names.map(encodeURIComponent).join(",")}`
      : `${API_BASE}/events/stream`;

    void (async () => {
      let response: Response;
      try {
        response = await fetch(url, { headers: streamHeaders() });
      } catch {
        // A connection that never opened is a dropped stream, not an error
        // to surface: the next attempt may well succeed.
        if (!closedByUs.current) scheduleReconnect();
        return;
      }
      if (closedByUs.current) return;

      if (response.status === 401) {
        // The credential this stream carried was refused. It is dropped here
        // exactly as a refused REST call drops it, so the next request does
        // not present the same dead token again.
        endSession();
      }
      if (!response.ok || !response.body) {
        scheduleReconnect();
        return;
      }

      attemptRef.current = 0;
      setAttempt(0);
      setState("open");

      const reader = response.body.getReader();
      readerRef.current = reader;
      const decoder = new TextDecoder();
      let buffer = "";
      try {
        while (true) {
          const { done, value } = await reader.read();
          if (closedByUs.current) break;
          buffer += decoder.decode(value, { stream: !done });
          let separator = /\r?\n\r?\n/.exec(buffer);
          while (separator) {
            const block = buffer.slice(0, separator.index);
            buffer = buffer.slice(separator.index + separator[0].length);
            const data = frameData(block);
            if (data) dispatch(data);
            separator = /\r?\n\r?\n/.exec(buffer);
          }
          if (done) break;
        }
      } catch {
        // A read that fails mid-stream is a dropped stream; the connection
        // is re-established below either way.
      } finally {
        reader.releaseLock();
        if (readerRef.current === reader) readerRef.current = null;
      }
      // The stream ended - the server closed it, or we stopped reading.
      if (!closedByUs.current) scheduleReconnect();
    })();
  }, [dispatch, scheduleReconnect]);

  useEffect(() => {
    connectRef.current = connect;
  }, [connect]);

  useEffect(() => {
    if (!enabled) {
      setState("closed");
      return;
    }
    closedByUs.current = false;
    attemptRef.current = 0;
    setAttempt(0);
    connect();
    return () => {
      closedByUs.current = true;
      clearRetry();
      // Cancelling the reader is what unblocks a read parked on a stream
      // that has nothing more to say.
      const reader = readerRef.current;
      readerRef.current = null;
      if (reader) {
        void reader.cancel().catch(() => {
          // A reader that has already failed has nothing left to cancel.
        });
      }
      setState("closed");
    };
  }, [enabled, connect, clearRetry]);

  return { state, lastEvent, attempt };
}
