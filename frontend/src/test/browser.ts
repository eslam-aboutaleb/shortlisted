/**
 * Fixture bootstrap, imported only by the dedicated Vite E2E dev target.
 */

import { setupWorker } from "msw/browser";

import { handlers } from "./handlers";

export const worker = setupWorker(...handlers);

export async function bootstrapTestMocks(): Promise<void> {
  if (window.localStorage.getItem("job-agent.msw") !== "on") return;
  await worker.start({ onUnhandledRequest: "bypass" });
  const marker = document.createElement("div");
  marker.textContent = "Test fixture";
  marker.setAttribute("data-testid", "test-fixture-marker");
  marker.style.cssText =
    "position:fixed;bottom:0;right:0;z-index:9999;padding:2px 8px;background:#111;color:#fff;font:12px sans-serif;pointer-events:none";
  document.body.append(marker);
}
