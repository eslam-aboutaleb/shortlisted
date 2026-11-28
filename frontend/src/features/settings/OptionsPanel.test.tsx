import { describe, expect, it } from "vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";

import "@/test/render"; // starts the shared MSW server
import { server } from "@/test/server";

import { OptionsPanel } from "./OptionsPanel";
import type { DashboardOptions } from "./options";

function document(overrides: Partial<DashboardOptions> = {}): DashboardOptions {
  return {
    feeds: [
      { name: "remotive", enabled: true },
      { name: "remoteok", enabled: true },
    ],
    mcp: {
      enabled: true,
      scopes: [
        { scope: "jobs:read", enabled: true, locked: false },
        { scope: "applications:submit", enabled: false, locked: true },
      ],
    },
    ...overrides,
  };
}

function renderPanel() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <OptionsPanel />
    </QueryClientProvider>,
  );
}

describe("job sources and agent access panel", () => {
  it("switches a feed off and sends exactly that change", async () => {
    let sent: unknown = null;
    server.use(
      http.get("/api/settings/options", () => HttpResponse.json(document())),
      http.patch("/api/settings/options", async ({ request }) => {
        sent = await request.json();
        return HttpResponse.json(
          document({
            feeds: [
              { name: "remotive", enabled: false },
              { name: "remoteok", enabled: true },
            ],
          }),
        );
      }),
    );
    renderPanel();

    await userEvent.click(await screen.findByRole("switch", { name: "Remotive feed" }));

    await waitFor(() => expect(sent).toEqual({ feeds: { remotive: false } }));
    await waitFor(() =>
      expect(screen.getByRole("switch", { name: "Remotive feed" })).not.toBeChecked(),
    );
  });

  it("shows the submit scope locked off and cannot be switched on", async () => {
    server.use(http.get("/api/settings/options", () => HttpResponse.json(document())));
    renderPanel();

    const submit = await screen.findByRole("switch", {
      name: "applications:submit scope",
    });
    expect(submit).toBeDisabled();
    expect(submit).not.toBeChecked();
  });

  it("lets the submit scope be switched when autopilot unlocks it", async () => {
    server.use(
      http.get("/api/settings/options", () =>
        HttpResponse.json(
          document({
            mcp: {
              enabled: true,
              scopes: [{ scope: "applications:submit", enabled: true, locked: false }],
            },
          }),
        ),
      ),
    );
    renderPanel();

    const submit = await screen.findByRole("switch", {
      name: "applications:submit scope",
    });
    expect(submit).toBeEnabled();
    expect(submit).toBeChecked();
  });

  it("says so when the options cannot be read", async () => {
    server.use(
      http.get("/api/settings/options", () =>
        HttpResponse.json({ detail: "down", title: "x", status: 500 }, { status: 500 }),
      ),
    );
    renderPanel();

    expect(await screen.findByText("These options are unavailable.")).toBeInTheDocument();
  });
});
