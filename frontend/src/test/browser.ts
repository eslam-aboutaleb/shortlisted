/**
 * Browser (Playwright e2e) MSW worker.
 *
 * The worker is only started when the page opts in via
 * `localStorage["job-agent.msw"] = "on"` (see `main.tsx`),
 * so the default dev-server experience and the shell e2e
 * suite keep talking to the real API. Unhandled requests
 * bypass the worker, so anything the handlers do not cover
 * (the SSE stream, the fake ATS) still reaches the network.
 */

import { setupWorker } from "msw/browser";

import { handlers } from "./handlers";

export const worker = setupWorker(...handlers);

export async function startMockServiceWorker(): Promise<void> {
  await worker.start({ onUnhandledRequest: "bypass" });
}
