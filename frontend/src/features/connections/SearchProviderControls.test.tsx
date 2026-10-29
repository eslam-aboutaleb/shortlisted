import { http, HttpResponse } from "msw";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { server } from "@/test/server";
import { renderAt, waitForRoute } from "@/test/render";
import type { ProviderCapability } from "@/lib/api";
import { connectionsHandlers } from "./msw";

const provider: ProviderCapability = {
  service_type: "search",
  provider_id: "fixture:public-board",
  supported: true,
  configured: true,
  enabled: true,
  authorized: true,
  reason: null,
  declared_scopes: ["search", "inspect_job"],
  allowed_scopes: ["search", "inspect_job"],
  revision: 0,
  test_only: true,
  configuration_mode: "restart_required",
  healthy: null,
  operational: false,
};

describe("search provider controls", () => {
  it("saves account enablement with a revision and refreshes the visible state", async () => {
    let current = { ...provider };
    const writes: unknown[] = [];
    server.use(...connectionsHandlers());
    server.use(
      http.get("*/api/connections/search/providers", () => HttpResponse.json([current])),
      http.post(
        "*/api/connections/search/providers/:provider/configure",
        async ({ request }) => {
          const body = (await request.json()) as {
            enabled: boolean;
            expected_revision: number;
          };
          writes.push(body);
          current = {
            ...current,
            enabled: body.enabled,
            authorized: body.enabled,
            revision: current.revision + 1,
          };
          return HttpResponse.json(current);
        },
      ),
    );
    renderAt("/connections");
    await waitForRoute("Tools & Connections Center");
    const user = userEvent.setup();
    await user.click(
      await screen.findByRole("button", {
        name: "Disable provider fixture:public-board",
      }),
    );
    await screen.findByRole("button", { name: "Enable provider fixture:public-board" });
    expect(writes).toEqual([{ enabled: false, expected_revision: 0 }]);
    expect(
      screen.getByText("Test provider · Disabled for your account"),
    ).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "Search jobs" })).toBeDisabled();
  });

  it("refreshes after a stale update instead of overwriting newer restrictions", async () => {
    let current = { ...provider };
    server.use(...connectionsHandlers());
    server.use(
      http.get("*/api/connections/search/providers", () => HttpResponse.json([current])),
      http.post("*/api/connections/search/providers/:provider/configure", () => {
        current = { ...current, allowed_scopes: ["inspect_job"], revision: 2 };
        return HttpResponse.json(
          { detail: "Provider settings changed; refresh before saving" },
          { status: 409 },
        );
      }),
    );
    renderAt("/connections");
    await waitForRoute("Tools & Connections Center");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("checkbox", { name: "Search jobs" }));
    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent(/settings changed/),
    );
    await waitFor(() =>
      expect(screen.getByRole("checkbox", { name: "Search jobs" })).not.toBeChecked(),
    );
    expect(screen.getByRole("checkbox", { name: "Read job details" })).toBeChecked();
  });
});
