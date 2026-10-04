import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";

import { createAppRouter } from "@/router";
import { QUERY_DEFAULTS } from "@/lib/queries";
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

  createRoot(container).render(
    <StrictMode>
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>
    </StrictMode>,
  );
}

void bootstrap();
