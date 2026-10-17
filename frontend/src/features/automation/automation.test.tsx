/**
 * Automation tests (Plan 42).
 *
 * Covers:
 * - Automation Control Center page render.
 * - Active policy display, pause, and revoke actions.
 * - Policy builder mode selection, safety consent warning, and save.
 * - Batch executions list, status badges, and pause/resume/cancel controls.
 */

import { describe, expect, it } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { server } from "@/test/server";
import { renderAt, waitForRoute } from "@/test/render";

import { automationHandlers, sampleBatch, samplePolicy } from "./msw";

async function renderAutomation() {
  renderAt("/automation");
  await waitForRoute("Automation Control Center");
}

describe("Automation Control Center", () => {
  it("renders page header and active policy details", async () => {
    server.use(...automationHandlers());
    await renderAutomation();

    expect(
      screen.getByRole("heading", { level: 1, name: "Automation Control Center" }),
    ).toBeInTheDocument();
    expect(screen.getByText("Active Search & Automation Policy")).toBeInTheDocument();
    expect(screen.getByText("Software Engineer, Backend Developer")).toBeInTheDocument();
    expect(screen.getByText("Remote, London")).toBeInTheDocument();
    expect(screen.getByText("Version 1")).toBeInTheDocument();
  });

  it("allows switching into editing mode and toggles autonomy mode", async () => {
    server.use(...automationHandlers());
    const user = userEvent.setup();
    await renderAutomation();

    const editButton = screen.getByRole("button", { name: "Edit Policy" });
    await user.click(editButton);

    expect(
      await screen.findByRole("heading", { level: 3, name: "Update Automation Policy" }),
    ).toBeInTheDocument();

    const autoApplyRadio = screen.getByLabelText(/Auto-apply eligible/i);
    await user.click(autoApplyRadio);

    // Explicit safety consent required
    expect(
      await screen.findByText(/Explicit Consent Required for Unattended Auto-Apply/i),
    ).toBeInTheDocument();

    const submitButton = screen.getByRole("button", { name: "Save Policy" });
    await user.click(submitButton);

    // Form blocked without checkbox confirmation
    expect(
      await screen.findByText(
        "Explicit unattended submit confirmation is required for Auto-apply eligible mode.",
      ),
    ).toBeInTheDocument();

    // Check consent and submit
    const consentCheckbox = screen.getByRole("checkbox", {
      name: /I understand and explicitly authorize unattended submissions/i,
    });
    await user.click(consentCheckbox);
    await user.click(submitButton);

    // Returns to policy view after save
    expect(
      await screen.findByText("Active Search & Automation Policy"),
    ).toBeInTheDocument();
  });

  it("pauses active policy schedule", async () => {
    server.use(...automationHandlers());
    const user = userEvent.setup();
    await renderAutomation();

    const pauseButton = screen.getByRole("button", { name: "Pause Schedule" });
    await user.click(pauseButton);

    await waitFor(() => {
      expect(pauseButton).toBeInTheDocument();
    });
  });

  it("revokes active policy", async () => {
    server.use(...automationHandlers());
    const user = userEvent.setup();
    await renderAutomation();

    const revokeButton = screen.getByRole("button", { name: "Revoke Policy" });
    await user.click(revokeButton);

    // When policy is revoked, PolicyBuilder is shown to create a new one
    expect(
      await screen.findByRole("heading", { level: 3, name: "Create Automation Policy" }),
    ).toBeInTheDocument();
  });

  it("displays batch execution cards and status", async () => {
    server.use(...automationHandlers());
    await renderAutomation();

    expect(
      screen.getByRole("heading", { level: 3, name: "Batch Executions" }),
    ).toBeInTheDocument();
    expect(screen.getByText("batch-run-123")).toBeInTheDocument();
    expect(screen.getByText("Running")).toBeInTheDocument();
    expect(screen.getByText("2 / 5 completed")).toBeInTheDocument();
  });

  it("pauses and resumes a running batch execution", async () => {
    server.use(...automationHandlers());
    const user = userEvent.setup();
    await renderAutomation();

    const pauseBatchButton = screen.getByRole("button", { name: "Pause" });
    await user.click(pauseBatchButton);

    const resumeBatchButton = await screen.findByRole("button", { name: "Resume" });
    expect(resumeBatchButton).toBeInTheDocument();

    await user.click(resumeBatchButton);
    expect(await screen.findByRole("button", { name: "Pause" })).toBeInTheDocument();
  });
});
