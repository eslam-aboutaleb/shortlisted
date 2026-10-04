/**
 * Shared test rendering for the application pages.
 *
 * Every page test renders through the real router (the same
 * `createAppRouter` the app ships) at a memory-history path,
 * inside a fresh `QueryClient`, so a test exercises the route
 * tree, the lazy chunk boundary and the query cache exactly
 * as a user does.
 *
 * jsdom implements neither `EventSource` nor `matchMedia`;
 * the browser view's stream hook needs the former, so it is
 * stubbed here the same way the app shell's tests stub it.
 */

import { render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider, createMemoryHistory } from "@tanstack/react-router";
import { afterEach, beforeAll, vi } from "vitest";

import { createAppRouter } from "@/router";
import { server } from "@/test/server";

/**
 * A stand-in for the browser's `EventSource`. Instances are
 * recorded so a test can push a frame into the stream the
 * page opened, rather than asserting on a hook in isolation.
 */
export class FakeEventSource {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSED = 2;
  static readonly instances: FakeEventSource[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((event: MessageEvent<string>) => void) | null = null;
  onerror: (() => void) | null = null;
  constructor(readonly url: string) {
    FakeEventSource.instances.push(this);
  }
  close() {}
  addEventListener() {}
  removeEventListener() {}
  /** Deliver one frame to the subscriber. */
  emit(payload: unknown) {
    this.onmessage?.(new MessageEvent("message", { data: JSON.stringify(payload) }));
  }
  /** The newest live stream, so a test can push into it. */
  static latest(): FakeEventSource {
    const last = FakeEventSource.instances.at(-1);
    if (!last) throw new Error("no EventSource was opened");
    return last;
  }
}

/**
 * jsdom implements neither pointer capture nor
 * `scrollIntoView`. Radix Select's trigger calls
 * `hasPointerCapture` on every pointer interaction and its
 * content scrolls the highlighted item into view on open,
 * so without these the status filter cannot be operated in a
 * test at all - which is exactly how a broken filter hides.
 */
function stubRadixPointerSupport() {
  if (typeof Element.prototype.hasPointerCapture !== "function") {
    Element.prototype.hasPointerCapture = () => false;
    Element.prototype.setPointerCapture = () => {};
    Element.prototype.releasePointerCapture = () => {};
  }
  if (typeof Element.prototype.scrollIntoView !== "function") {
    Element.prototype.scrollIntoView = () => {};
  }
}

beforeAll(() => {
  server.listen({ onUnhandledRequest: "bypass" });
  vi.stubGlobal("EventSource", FakeEventSource);
  stubRadixPointerSupport();
});

afterEach(() => {
  FakeEventSource.instances.length = 0;
  server.resetHandlers();
});

/** Render the app at `path`, with an isolated query cache. */
export function renderAt(path: string) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  const router = createAppRouter();
  const history = createMemoryHistory({ initialEntries: [path] });
  return render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} history={history} />
    </QueryClientProvider>,
  );
}

/**
 * Wait until the route's lazy chunk has loaded and its own
 * loading state has cleared.
 *
 * Waiting for the h1 alone is not enough: the page header
 * renders above the data, so an h1 appears while the query
 * is still in flight, and every assertion made at that
 * moment races the fetch. Waiting for the h1 *and* the
 * absence of the page's own "Loading ..." status means a test
 * that reaches the next line is looking at settled data.
 *
 * The match is `/^Loading /` with its space, the same
 * convention the e2e suite uses: the route-level chunk
 * fallback is labelled "Loading" (no space, no ellipsis
 * word) while a page's own loading state names what it is
 * loading, so this waits for the latter and not the former.
 */
export async function waitForRoute(heading: string | RegExp) {
  // The default 1s is tight once the whole suite runs in parallel:
  // the route chunk, five MSW requests and the query settle all
  // have to happen first. A timeout here would be a flaky test
  // rather than a real failure, so the wait is given room.
  await screen.findByRole("heading", { level: 1, name: heading }, {
    timeout: 5_000,
  });
  await waitForData();
}

/** Wait until no page is showing its own "Loading ..." state. */
export async function waitForData() {
  await waitFor(
    () => {
      expect(
        screen
          .queryAllByRole("status")
          .filter((node) => /^Loading /.test(node.textContent ?? "")),
      ).toHaveLength(0);
    },
    // The shared `useApplications` hook carries the app's `retry: 1`
    // policy, so a failing list takes one backoff to surface. Waiting
    // less than that would assert against a page that is still retrying
    // rather than against the state the candidate would see.
    { timeout: 5_000 },
  );
}
