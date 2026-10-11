import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";

import { createAppRouter } from "@/router";
import { QUERY_DEFAULTS } from "@/lib/queries";
import { loadAuthSession } from "@/lib/auth";
import "@/styles/globals.css";

/**
 * E2E mocking switch. The Playwright suites that need a
 * controlled API (journeys, errors, visual baselines) set
 * `localStorage["job-agent.msw"] = "on"` via an init
 * script before the first navigation; every other session
 * - including the dev server and the shell e2e suite -
 * talks to the real API. The service worker only
 * intercepts requests once started, so the flag costs
 * nothing when it is off.
 */
const MOCKING_STORAGE_KEY = "job-agent.msw";

function mockingEnabled(): boolean {
  try {
    return window.localStorage.getItem(MOCKING_STORAGE_KEY) === "on";
  } catch {
    return false;
  }
}

const queryClient = new QueryClient({
  defaultOptions: {
    queries: QUERY_DEFAULTS,
  },
});

const router = createAppRouter();

const container = document.getElementById("root");

async function bootstrap() {
  if (!container) throw new Error("#root is missing from index.html");

  if (mockingEnabled()) {
    // Started before the first render so no request escapes
    // to the real API during the initial page load.
    const { startMockServiceWorker } = await import("@/test/browser");
    await startMockServiceWorker();
  }

  // The session is read before the first render, not in a component: the
  // router guard reads the store synchronously inside `beforeLoad`, which
  // runs before anything mounts. A guard that raced this request would
  // bounce a signed-in candidate to the login page on every reload, and
  // one that treated an unread session as "sign in" would do it on the
  // default single-user deployment too.
  //
  // The call cannot hang the app or fail it: the wait is bounded and a
  // refused read resolves to the anonymous default, leaving every page to
  // report its own trouble.
  await loadAuthSession();

  createRoot(container).render(
    <StrictMode>
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>
    </StrictMode>,
  );
}

void bootstrap();
