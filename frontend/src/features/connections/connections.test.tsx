/**
 * Tests for Tools & Connections Center (Plan 43 / Issue #2).
 */

import { describe, expect, it } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { server } from "@/test/server";
import { renderAt, waitForRoute } from "@/test/render";

import { connectionsHandlers } from "./msw";

async function renderConnections() {
  renderAt("/connections");
  await waitForRoute("Tools & Connections Center");
}

describe("Tools & Connections Center", () => {
  it("renders page header and tool capabilities inventory", async () => {
    server.use(...connectionsHandlers());
    await renderConnections();

    expect(
      screen.getByRole("heading", { level: 1, name: "Tools & Connections Center" }),
    ).toBeInTheDocument();
    expect(screen.getByText("Active Tool Capabilities")).toBeInTheDocument();
    expect(screen.getByText("Web & Job Search Provider")).toBeInTheDocument();
    expect(screen.getByText("Autonomous Browser Worker")).toBeInTheDocument();
    expect(screen.getByText("Resume & Document Parser")).toBeInTheDocument();
    expect(screen.getByText("Brave Search MCP Provider")).toBeInTheDocument();
    expect(screen.getByText("WebMCP Browser & Employer Bridge")).toBeInTheDocument();
    expect(screen.getByText("GitHub Portfolio MCP (Read-Only)")).toBeInTheDocument();
    expect(screen.getByText("MCP Server Ecosystem")).toBeInTheDocument();
    expect(screen.getByText("WebMCP Browser Support")).toBeInTheDocument();
  });

  it("runs diagnostic test on connection capability and shows latency", async () => {
    server.use(...connectionsHandlers());
    const user = userEvent.setup();
    await renderConnections();

    const testButtons = screen.getAllByRole("button", { name: "Test Diagnostic" });
    expect(testButtons.length).toBeGreaterThan(0);
    const firstTestBtn = testButtons[0];
    expect(firstTestBtn).toBeDefined();
    await user.click(firstTestBtn!);

    await waitFor(() => {
      expect(screen.getByText(/preflight check passed/i)).toBeInTheDocument();
      expect(screen.getByText(/Latency: 45.2ms/i)).toBeInTheDocument();
    });
  });

  it("renders ATS compatibility matrix table", async () => {
    server.use(...connectionsHandlers());
    await renderConnections();

    expect(screen.getByText("ATS Compatibility Matrix")).toBeInTheDocument();
    expect(screen.getByText("Greenhouse")).toBeInTheDocument();
    expect(screen.getByText("Lever")).toBeInTheDocument();
    expect(screen.getByText("Workday")).toBeInTheDocument();
    expect(
      screen.getByText("Full multipart and iframe support verified."),
    ).toBeInTheDocument();
  });
});

it("shows setup blockers and basic health without granting workflow capability", async () => {
  const { http, HttpResponse } = await import("msw");
  server.use(...connectionsHandlers());
  server.use(
    http.get("*/api/connections", () =>
      HttpResponse.json([
        {
          service_type: "search",
          name: "Search setup",
          status: "not_configured",
          enabled: true,
          supported: true,
          configured: false,
          scopes: [],
          metadata: {},
          reason: "CONFIGURATION_REQUIRED",
        },
        {
          service_type: "browser",
          name: "Basic browser",
          status: "available",
          enabled: true,
          supported: true,
          configured: true,
          healthy: true,
          operational: false,
          scopes: [],
          metadata: {},
        },
        {
          service_type: "voice",
          name: "Unavailable voice",
          status: "not_configured",
          enabled: false,
          supported: false,
          configured: false,
          scopes: [],
          metadata: {},
          reason: "NO_ADAPTER",
        },
      ]),
    ),
  );
  await renderConnections();
  expect(screen.getByText("Setup required")).toBeVisible();
  expect(screen.getByText("Workflow unverified")).toBeVisible();
  expect(screen.getByText("Setup unavailable")).toBeVisible();
  expect(screen.queryByText("Connected")).not.toBeInTheDocument();
  expect(screen.queryByText("Default scopes")).not.toBeInTheDocument();
  const voice = screen.getByRole("region", { name: "Unavailable voice" });
  expect(voice).toHaveTextContent("No executable adapter");
});
