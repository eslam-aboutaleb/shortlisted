/**
 * SSE subscription with reconnect and exponential backoff.
 *
 * Application progress arrives over `/api/events/stream`. The stream can drop
 * for ordinary reasons - a laptop sleep, a proxy timeout, an API restart - so
 * reconnect is normal operation rather than an error path. The UI shows a
 * "reconnecting" state instead of pretending the data is live.
 *
 * Backoff is capped and jittered: without jitter, every open tab retries in
 * lockstep and stampedes the API on restart.
 */

import { useCallback, useEffect, useRef, useState } from "react";

export type ConnectionState = "connecting" | "open" | "reconnecting" | "closed";

export interface DomainEvent {
  name: string;
  occurred_at: string;
  candidate_id: string;
  payload: Record<string, unknown>;
  trace_id?: string | null;
  application_id?: string | null;
  job_id?: string | null;
}

export interface UseEventStreamOptions {
  /** Event names to subscribe to. Omit for all. */
  events?: string[];
  /** Initial backoff, doubled up to `maxDelayMs`. */
  initialDelayMs?: number;
  maxDelayMs?: number;
  onEvent?: (event: DomainEvent) => void;
  enabled?: boolean;
}

const DEFAULTS = { initialDelayMs: 1_000, maxDelayMs: 30_000 } as const;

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

  // Kept in refs so changing the callback or the event filter does not tear
  // down and rebuild the connection on every render.
  const handler = useRef(onEvent);
  handler.current = onEvent;
  const filter = useRef(events);
  filter.current = events;

  const sourceRef = useRef<EventSource | null>(null);
  // `connect` and `scheduleReconnect` reference each other. A ref breaks the
  // cycle without either closure capturing a stale function.
  const connectRef = useRef<() => void>(() => {});
  const retryTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const attemptRef = useRef(0);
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
    // Full jitter: spreads retries so many clients do not reconnect at once.
    const delay = Math.round(exponential / 2 + Math.random() * (exponential / 2));

    retryTimer.current = setTimeout(() => {
      sourceRef.current?.close();
      connectRef.current();
    }, delay);
  }, [initialDelayMs, maxDelayMs]);

  const connect = useCallback(() => {
    if (closedByUs.current) return;
    const names = filter.current;
    const url = names?.length
      ? `/api/events/stream?events=${names.map(encodeURIComponent).join(",")}`
      : "/api/events/stream";

    const source = new EventSource(url);
    sourceRef.current = source;

    source.onopen = () => {
      attemptRef.current = 0;
      setAttempt(0);
      setState("open");
    };

    // The server names each frame, so subscribe to the generic message handler
    // and dispatch by `event.type`; a fixed list would miss new event names.
    source.onmessage = (message: MessageEvent<string>) => {
      dispatch(message);
    };

    source.onerror = () => {
      // EventSource retries on its own, but its backoff is unbounded and
      // invisible. Close it and manage the schedule ourselves.
      source.close();
      scheduleReconnect();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const dispatch = useCallback((message: MessageEvent<string>) => {
    let parsed: DomainEvent;
    try {
      parsed = JSON.parse(message.data) as DomainEvent;
    } catch {
      // A malformed frame must not kill the stream; the next one may be fine.
      return;
    }
    if (parsed.name === "connected") return;
    setLastEvent(parsed);
    handler.current?.(parsed);
  }, []);

  useEffect(() => {
    connectRef.current = connect;
  }, [connect]);

  useEffect(() => {
    if (!enabled) {
      setState("closed");
      return;
    }
    closedByUs.current = false;
    connect();
    return () => {
      closedByUs.current = true;
      clearRetry();
      sourceRef.current?.close();
      sourceRef.current = null;
      setState("closed");
    };
  }, [enabled, connect, clearRetry]);

  return { state, lastEvent, attempt };
}
