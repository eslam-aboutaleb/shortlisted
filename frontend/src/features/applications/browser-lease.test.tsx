/**
 * Tests for Browser Work & Control Lease Banner (Plan 43 / Issue #2).
 */

import { describe, expect, it } from "vitest";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { server } from "@/test/server";
import { connectionsHandlers } from "@/features/connections/msw";
import { reviewHandlers, applicationDetail, reviewPlan } from "./msw";
import { renderAt, waitForRoute } from "./test-render";

describe("Browser Control Lease in BrowserView", () => {
  it("renders initial agent lease and allows user takeover and handback", async () => {
    const detail = applicationDetail({
      status: "PREPARING",
      plan: reviewPlan(),
    });
    server.use(...reviewHandlers({ detail }), ...connectionsHandlers());
    const user = userEvent.setup();

    renderAt("/applications/app-123/browser");
    await waitForRoute("Browser Automation");

    // Initial state: Agent Exclusive
    expect(
      await screen.findByText(/Control Lease: Agent Exclusive/i),
    ).toBeInTheDocument();
    const takeoverBtn = screen.getByRole("button", { name: /Take Over Control/i });
    expect(takeoverBtn).toBeInTheDocument();

    // Candidate takes over control
    await user.click(takeoverBtn);

    // User takeover state
    expect(
      await screen.findByText(/Control Lease: Candidate \(Manual\)/i),
    ).toBeInTheDocument();
    const handbackBtn = screen.getByRole("button", { name: /Hand Back to Agent/i });
    expect(handbackBtn).toBeInTheDocument();

    // Hand control back to agent
    await user.click(handbackBtn);

    // Handback verified
    expect(
      await screen.findByText(/Control Lease: Agent Exclusive/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/Checkpoint Verified/i)).toBeInTheDocument();
  });
});
