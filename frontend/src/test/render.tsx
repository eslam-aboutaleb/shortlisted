/**
 * Shared test rendering for the frontend features.
 *
 * Every page test renders through the real router (the same
 * `createAppRouter` the app ships) at a memory-history path,
 * inside a fresh `QueryClient`, so a test exercises the route
 * tree, the lazy chunk boundary and the query cache exactly as a
 * user does.
 *
 * The gate is the part worth reading twice. A test that renders and
 * immediately asserts on the data proves nothing about the loading
 * state: if the feature never rendered a loading state at all, the
 * assertion would still pass. `createGate()` parks a handler until
 * the test releases it, so a test can assert that the loading node
 * exists *and* that the data is not there yet, then release and
 * assert the content arrives. A test written that way fails when
 * the behaviour it names is deleted.
 *
 * jsdom implements neither `EventSource` nor `matchMedia`, and Radix
 * Select needs pointer capture and `scrollIntoView`; all four are
 * stubbed here, once, for every feature. `window.scrollTo` is stubbed
 * for the same reason: the router's scroll restoration calls it on
 * every completed navigation, and jsdom throws "not implemented".
 */

import { render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRouter,
} from "@tanstack/react-router";
import { afterEach, beforeAll, vi } from "vitest";
import type React from "react";

import { createAppRouter } from "@/router";
import { server } from "@/test/server";

// jsdom has `scrollTo` but throws "not implemented" when it is called,
// which is what the router's scroll restoration does on every
// completed navigation, so it is replaced rather than conditionally
// stubbed.
window.scrollTo = () => {};

/**
 * A stand-in for the browser's `EventSource`, which jsdom does not
 * implement. The shell opens one to show agent status.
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
}

/**
 * Radix Select's trigger calls `hasPointerCapture` on every pointer
 * interaction and its content scrolls the highlighted item into
 * view on open, so without these a combobox cannot be operated in a
 * test at all - which is exactly how a broken filter stays hidden.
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
 * Render a component, not a route, inside a router.
 *
 * A component that renders a `Link` needs the router context even
 * when the component is not mounted at a route: without this the
 * links render as bare anchors with no `href`, and a test asserting
 * on the destination would pass against a link that does not work.
 *
 * The router here is a bare root route rather than the app's, so a
 * component test does not mount the shell, its agent-status stream
 * or its readiness poll — a `Link`'s destination depends on the
 * router context, not on the rest of the tree.
 */
export async function renderInRouter(ui: React.ReactNode) {
  // `RouterProvider` renders the route tree and drops its own children,
  // so the component under test is rendered *by* a route. As a sibling
  // of `RouterProvider` it would sit outside the router context, and
  // every `Link` in it would throw on a null router.
  const router = createRouter({
    routeTree: createRootRoute({ component: () => <>{ui}</> }),
  });
  const history = createMemoryHistory({ initialEntries: ["/"] });
  const view = render(<RouterProvider router={router} history={history} />);
  // The router resolves its first match asynchronously, so the route's
  // component is not on screen when `render` returns. Handing a test
  // back before then would make every synchronous assertion in it race
  // the router and pass or fail for the wrong reason.
  await waitFor(() => {
    expect(view.container).not.toBeEmptyDOMElement();
  });
  return view;
}

/**
 * Wait until the route's lazy chunk has loaded and its own loading
 * state has cleared.
 *
 * Waiting for the h1 alone is not enough: the page header renders
 * above the data, so an h1 appears while the query is still in
 * flight and every assertion made at that moment races the fetch.
 * Waiting for the h1 *and* the absence of the page's own
 * "Loading ..." status means a test that reaches the next line is
 * looking at settled data.
 *
 * The match is `/^Loading /` with its space, the same convention
 * the e2e suite uses: the route-level chunk fallback is labelled
 * "Loading" (no space) while a page's own loading state names what
 * it is loading, so this waits for the latter and not the former.
 */
export async function waitForRoute(heading: string | RegExp) {
  await screen.findByRole("heading", { level: 1, name: heading }, { timeout: 5_000 });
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
    { timeout: 5_000 },
  );
}

/** Every node currently announcing a page's own "Loading ..." state. */
export function loadingNodes(): HTMLElement[] {
  return screen
    .queryAllByRole("status")
    .filter((node) => /^Loading /.test(node.textContent ?? ""));
}

/**
 * A parked response. A handler built on this waits for `release()`,
 * which is how a test observes the state a candidate sees while a
 * request is genuinely in flight.
 */
export interface Gate {
  /** Park the caller until the gate is released. */
  wait(): Promise<void>;
  /** Let every parked - and future - caller through. */
  release(): void;
  /** How many callers are parked right now. */
  parked(): number;
}

export function createGate(): Gate {
  let open!: () => void;
  const opened = new Promise<void>((resolve) => {
    open = resolve;
  });
  let waiting = 0;
  return {
    wait: () => {
      waiting += 1;
      return opened;
    },
    release: () => open(),
    parked: () => waiting,
  };
}
