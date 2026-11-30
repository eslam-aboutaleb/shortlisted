import "@testing-library/jest-dom/vitest";
import { afterEach, beforeEach, vi } from "vitest";
import { cleanup, configure } from "@testing-library/react";

// ---------------------------------------------------------------------------
// Waiting
// ---------------------------------------------------------------------------

/**
 * How long a `findBy*` query waits for the state it asserts on.
 *
 * The library's default is one second, which is enough on an idle machine and
 * not always enough on a loaded one: the first render of a route waits on
 * mocked network replies, and when the whole suite is competing for the CPU
 * that can take longer than a second. Two tests failed that way and looked
 * flaky rather than wrong - the state they wait for does arrive.
 *
 * The wait is what changes here. Nothing is skipped and no assertion is
 * loosened: a screen that never renders still fails, after five seconds
 * instead of one.
 */
configure({ asyncUtilTimeout: 5000 });

// ---------------------------------------------------------------------------
// XMLHttpRequest
// ---------------------------------------------------------------------------

/**
 * jsdom's own `XMLHttpRequest` is what the upload actually reaches: MSW's node
 * server patches the XHR surface for Node's own `http`, which is not the one
 * jsdom installs, so the upload escapes the mock server and dials a port
 * nothing is listening on. It then stalls with no progress and no response
 * until the environment tears the test down — which is exactly the state the
 * two CV-upload tests used to fail in.
 *
 * This stub closes that boundary the way a test double should: it answers the
 * one upload call the wizard makes and drives the same events a real browser
 * drives, so `upload.onprogress` and the response body the client parses are
 * both genuinely exercised. The e2e journey (`e2e/onboarding.spec.ts`) stays
 * the real-browser check for the same invariant.
 */

/** One scripted answer to an `XMLHttpRequest`. */
interface XhrStub {
  readonly status: number;
  /** Serialised for the client's own `JSON.parse` to read back. */
  readonly body?: unknown;
  /** `loaded`/`total` pairs reported to `upload.onprogress`, in order. */
  readonly progress?: readonly { readonly loaded: number; readonly total: number }[];
}

/** One progress event a stubbed upload reported. */
export interface XhrProgressEvent {
  readonly url: string;
  readonly loaded: number;
  readonly total: number;
}

/** Every progress event reported since the last reset, oldest first. */
export const xhrProgressLog: XhrProgressEvent[] = [];

const XHR_STUBS = new Map<string, XhrStub>();

// The wizard's upload endpoint, answered exactly as `POST /api/resumes` does:
// the resume row the parse poll then waits on.
XHR_STUBS.set("POST /api/resumes", {
  status: 201,
  body: {
    id: "resume-1",
    filename: "cv.pdf",
    content_type: "application/pdf",
    content_hash: "hash-1",
    size_bytes: 1024,
    is_scanned: false,
    page_count: 1,
    warnings: [],
    already_stored: false,
  },
  progress: [
    { loaded: 50, total: 100 },
    { loaded: 100, total: 100 },
  ],
});

/**
 * The path half of a URL, so a stub can be addressed the same way whether the
 * client wrote `/api/resumes` or an absolute origin. `.invalid` is reserved and
 * can never be a real host, so the base is a placeholder and never contacted.
 */
function pathOf(url: string): string {
  try {
    return new URL(url, "http://stub.invalid/").pathname;
  } catch {
    return url;
  }
}

type ProgressHandler = (event: ProgressEvent) => void;
type SimpleHandler = () => void;

/** The `XMLHttpRequestUpload` half: progress, never the response. */
class FakeXhrUpload {
  onprogress: ProgressHandler | null = null;
}

class FakeXMLHttpRequest {
  static readonly UNSENT = 0;
  static readonly OPENED = 1;
  static readonly HEADERS_RECEIVED = 2;
  static readonly LOADING = 3;
  static readonly DONE = 4;

  readonly upload = new FakeXhrUpload();
  readyState = 0;
  status = 0;
  statusText = "";
  responseText = "";
  onreadystatechange: SimpleHandler | null = null;
  onload: SimpleHandler | null = null;
  onerror: SimpleHandler | null = null;
  onabort: SimpleHandler | null = null;

  private method = "GET";
  private url = "";
  private answered = false;

  open(method: string, url: string): void {
    this.method = method;
    this.url = url;
    this.readyState = 1;
    this.onreadystatechange?.();
  }

  setRequestHeader(): void {}

  send(): void {
    if (this.answered) return;
    this.answered = true;
    const stub = XHR_STUBS.get(`${this.method.toUpperCase()} ${pathOf(this.url)}`);
    if (stub) {
      this.respond(stub);
      return;
    }
    // Unscripted requests must fail loudly rather than hang: a silent stall
    // reads as a slow server, and the test would time out instead of naming
    // the request nobody anticipated.
    console.error(
      `stubbed XMLHttpRequest: no scripted response for ${this.method} ${this.url}`,
    );
    this.fail();
  }

  abort(): void {
    if (this.answered) return;
    this.answered = true;
    this.status = 0;
    this.readyState = 4;
    setTimeout(() => this.onabort?.(), 0);
  }

  private respond(stub: XhrStub): void {
    // One macrotask per step, in order, so each state change is its own turn
    // of the event loop — which is what lets React render between them.
    const script: SimpleHandler[] = [
      () => {
        this.status = stub.status;
        this.readyState = 2;
        this.onreadystatechange?.();
      },
      () => {
        this.readyState = 3;
        this.onreadystatechange?.();
      },
    ];
    for (const step of stub.progress ?? []) {
      script.push(() => {
        const url = pathOf(this.url);
        xhrProgressLog.push({ url, loaded: step.loaded, total: step.total });
        this.upload.onprogress?.({
          type: "progress",
          lengthComputable: true,
          loaded: step.loaded,
          total: step.total,
        } as ProgressEvent);
      });
    }
    script.push(() => {
      this.readyState = 4;
      this.responseText = stub.body === undefined ? "" : JSON.stringify(stub.body);
      this.onreadystatechange?.();
      this.onload?.();
    });
    for (const step of script) setTimeout(step, 0);
  }

  private fail(): void {
    this.status = 0;
    this.readyState = 4;
    setTimeout(() => this.onerror?.(), 0);
  }
}

// Node 26 ships an experimental global `localStorage` that jsdom
// delegates to, and it exists only when Node runs with
// `--localstorage-file`. Without the flag `window.localStorage` is
// `undefined` here even though `sessionStorage` is jsdom's own, and
// every test that asserts on the stored session token would crash on
// `undefined.getItem`. The stub below is the same shape jsdom's own
// storage has, backed by a Map, so the session tests exercise the
// real read/write path the app takes.
class FakeStorage implements Storage {
  private store = new Map<string, string>();

  get length(): number {
    return this.store.size;
  }

  clear(): void {
    this.store.clear();
  }

  getItem(key: string): string | null {
    return this.store.get(key) ?? null;
  }

  key(index: number): string | null {
    return Array.from(this.store.keys())[index] ?? null;
  }

  removeItem(key: string): void {
    this.store.delete(key);
  }

  setItem(key: string, value: string): void {
    this.store.set(key, String(value));
  }
}

const localStorageStub = new FakeStorage();
if (!window.localStorage) {
  Object.defineProperty(window, "localStorage", {
    configurable: true,
    value: localStorageStub,
  });
}

// jsdom has `scrollTo` but throws "not implemented" when it is called,
// which is what the router's scroll restoration does on every completed
// navigation, so it is replaced rather than conditionally stubbed.
window.scrollTo = () => {};

// jsdom implements neither of these, and Radix primitives call both.
beforeEach(() => {
  if (!window.matchMedia) {
    window.matchMedia = (query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    });
  }
  if (!globalThis.ResizeObserver) {
    globalThis.ResizeObserver = class {
      observe() {}
      unobserve() {}
      disconnect() {}
    };
  }
  xhrProgressLog.length = 0;
  // A token one test stored must not ride into the next one: the
  // session tests assert on an empty store as much as on a full one.
  localStorageStub.clear();
  vi.stubGlobal("XMLHttpRequest", FakeXMLHttpRequest);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});
