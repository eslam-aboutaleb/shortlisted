/**
 * A server-sent event stream, as a test double.
 *
 * The hook opens the stream with `fetch` and reads a `ReadableStream`, because
 * `EventSource` cannot send a header of any kind - on a token-protected API
 * the connection would simply be refused. A stand-in therefore has to be a
 * `fetch` stub that answers with a streaming `Response`, not an
 * `EventSource` stand-in, and it has to remember the request it answered so a
 * test can prove the credential travelled on it.
 *
 * The double is shared rather than per-file: `AppShell` opens a stream for
 * the agent status and the page under test opens its own, so a test has to be
 * able to tell them apart by URL.
 */

import { vi } from "vitest";

const encoder = new TextEncoder();

/** How the stub answers a connection: with an open stream, or not at all. */
type Answering = "open" | "refused";

let answering: Answering = "open";

/** Every connection attempted since the last reset, opened or refused. */
let attempts = 0;

/** How many times the hook has tried to open the stream. */
export function connectionAttempts(): number {
  return attempts;
}

/** One SSE frame: a `data:` line and the blank line that ends it. */
export function sseFrame(payload: unknown): string {
  return `data: ${JSON.stringify(payload)}\n\n`;
}

/** One open stream, as the hook sees it. */
export class FakeEventStream {
  static readonly instances: FakeEventStream[] = [];

  /** The URL asked for, which carries the event filter as a query string. */
  readonly url: string;
  /** The headers sent, including the credential when one is held. */
  readonly headers: Record<string, string>;

  readonly body: ReadableStream<Uint8Array>;

  private controller: ReadableStreamDefaultController<Uint8Array> | null = null;
  private ended = false;
  private cancelled = false;

  constructor(url: string, headers: Record<string, string>) {
    this.url = url;
    this.headers = headers;
    FakeEventStream.instances.push(this);
    // A real stream, so the hook parses bytes through a real decoder rather
    // than through a shape this double invented.
    this.body = new ReadableStream<Uint8Array>({
      start: (controller) => {
        this.controller = controller;
      },
      cancel: () => {
        this.cancelled = true;
      },
    });
  }

  /** Write one raw chunk. A chunk may end anywhere, mid-frame included. */
  write(chunk: string): void {
    if (this.ended) return;
    try {
      this.controller?.enqueue(encoder.encode(chunk));
    } catch {
      // A chunk racing the close is a chunk nobody reads.
    }
  }

  /** Deliver one domain event as a complete frame. */
  emit(payload: unknown): void {
    this.write(sseFrame(payload));
  }

  /** The server closing the stream: the drop the hook reconnects from. */
  drop(): void {
    if (this.ended) return;
    this.ended = true;
    try {
      this.controller?.close();
    } catch {
      // Already closed by the reader's own cancel.
    }
  }

  /** True once this tab cancelled the read, which is what an unmount does. */
  get wasCancelled(): boolean {
    return this.cancelled;
  }

  /** The newest stream opened, or nothing when none was. */
  static latest(): FakeEventStream | null {
    return FakeEventStream.instances.at(-1) ?? null;
  }

  /** Every stream whose URL contains `needle`, oldest first. */
  static opened(needle: string): FakeEventStream[] {
    return FakeEventStream.instances.filter((stream) => stream.url.includes(needle));
  }

  /** The newest stream matching `needle`, or nothing when none was. */
  static latestOpened(needle: string): FakeEventStream | null {
    return FakeEventStream.opened(needle).at(-1) ?? null;
  }
}

/** Forget every recorded stream and answer connections normally again. */
export function resetEventStreams(): void {
  answering = "open";
  attempts = 0;
  FakeEventStream.instances.length = 0;
}

/** The URL a `fetch` was handed, in whichever of the three shapes it came. */
function requestUrl(input: RequestInfo | URL): string {
  if (typeof input === "string") return input;
  if (input instanceof URL) return input.pathname;
  return input.url;
}

/**
 * Answer the event stream, and nothing else.
 *
 * `server.listen()` has already patched `fetch` by the time this is called, so
 * the patched function is captured and delegated to: replacing `fetch`
 * outright would take the mock server's API with it, and every page reading
 * real fixtures would never load. Only the stream is what is under test here.
 */
export function stubEventStream(): void {
  const intercepted = globalThis.fetch;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = requestUrl(input);
      if (!url.includes("/events/stream")) {
        return intercepted(input, init);
      }
      attempts += 1;
      if (answering === "refused") throw new TypeError("Failed to fetch");
      const stream = new FakeEventStream(url, {
        ...(init?.headers as Record<string, string> | undefined),
      });
      return new Response(stream.body, {
        status: 200,
        headers: { "content-type": "text/event-stream" },
      });
    }),
  );
}

/**
 * Refuse every later connection.
 *
 * A connection that never opens is the one case that never resets the
 * backoff, so it is the only way to observe the exponent climbing rather than
 * restarting from zero after every successful open.
 */
export function refuseEventStreams(): void {
  answering = "refused";
}

/** Answer connections with a stream again. */
export function acceptEventStreams(): void {
  answering = "open";
}
