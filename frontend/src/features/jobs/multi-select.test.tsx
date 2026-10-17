/**
 * Multi-job selection and batch start tests (Plan 42).
 *
 * Covers:
 * - Entering and exiting multi-select mode on JobsPage.
 * - Selecting individual jobs via card checkboxes.
 * - Selecting all jobs on page and clearing selection.
 * - Sticky batch action bar.
 * - Batch start confirmation modal and autonomy mode selection.
 * - Explicit safety consent requirement for AUTO_APPLY_ELIGIBLE mode.
 * - Dispatching batch execution to backend.
 */

import { describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";

import { server } from "@/test/server";
import { renderAt, waitForRoute } from "@/test/render";

import { jobHandlers, jobList, jobSummary } from "./msw";
import type { BatchRun, BatchStartRequest } from "@/lib/api";

const jobOne = jobSummary({
  id: "job-1",
  title: "Senior Backend Engineer",
  company: "Acme Corp",
});

const jobTwo = jobSummary({
  id: "job-2",
  title: "Staff Data Engineer",
  company: "Globex",
});

async function renderJobs() {
  renderAt("/jobs");
  await waitForRoute("Jobs");
}

describe("Jobs page multi-select and batch actions", () => {
  it("toggles multi-select mode and renders checkboxes on cards", async () => {
    server.use(...jobHandlers({ pages: [jobList([jobOne, jobTwo])] }));
    const user = userEvent.setup();
    await renderJobs();

    const selectButton = screen.getByRole("button", { name: "Select jobs" });
    expect(selectButton).toHaveAttribute("aria-pressed", "false");
    expect(
      screen.queryByRole("checkbox", { name: /Select Senior Backend Engineer/i }),
    ).not.toBeInTheDocument();

    // Enter select mode
    await user.click(selectButton);

    expect(screen.getByRole("button", { name: "Cancel selection" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(
      screen.getByRole("checkbox", { name: /Select Senior Backend Engineer/i }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("checkbox", { name: /Select Staff Data Engineer/i }),
    ).toBeInTheDocument();

    // Exit select mode
    await user.click(screen.getByRole("button", { name: "Cancel selection" }));
    expect(screen.getByRole("button", { name: "Select jobs" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
    expect(
      screen.queryByRole("checkbox", { name: /Select Senior Backend Engineer/i }),
    ).not.toBeInTheDocument();
  });

  it("selects individual job cards and displays the sticky action bar", async () => {
    server.use(...jobHandlers({ pages: [jobList([jobOne, jobTwo])] }));
    const user = userEvent.setup();
    await renderJobs();

    await user.click(screen.getByRole("button", { name: "Select jobs" }));

    const jobOneCheckbox = screen.getByRole("checkbox", {
      name: /Select Senior Backend Engineer/i,
    });
    expect(jobOneCheckbox).not.toBeChecked();

    await user.click(jobOneCheckbox);
    expect(jobOneCheckbox).toBeChecked();

    // Sticky action bar
    const batchBar = screen.getByRole("region", { name: "Batch actions" });
    expect(within(batchBar).getByText("1 selected")).toBeInTheDocument();
    expect(
      within(batchBar).getByRole("button", { name: "Apply to selected (1)" }),
    ).toBeInTheDocument();
  });

  it("selects all jobs on page and clears selection", async () => {
    server.use(...jobHandlers({ pages: [jobList([jobOne, jobTwo])] }));
    const user = userEvent.setup();
    await renderJobs();

    await user.click(screen.getByRole("button", { name: "Select jobs" }));

    // Select all on page
    const selectAllButton = screen.getByRole("button", { name: /Select all on page/i });
    await user.click(selectAllButton);

    const batchBar = screen.getByRole("region", { name: "Batch actions" });
    expect(within(batchBar).getByText("2 selected")).toBeInTheDocument();
    expect(
      screen.getByRole("checkbox", { name: /Select Senior Backend Engineer/i }),
    ).toBeChecked();
    expect(
      screen.getByRole("checkbox", { name: /Select Staff Data Engineer/i }),
    ).toBeChecked();

    // Clear selection
    const clearButton = within(batchBar).getByRole("button", { name: "Clear" });
    await user.click(clearButton);

    expect(within(batchBar).getByText("0 selected")).toBeInTheDocument();
    expect(
      screen.getByRole("checkbox", { name: /Select Senior Backend Engineer/i }),
    ).not.toBeChecked();
    expect(
      screen.getByRole("checkbox", { name: /Select Staff Data Engineer/i }),
    ).not.toBeChecked();
  });

  it("opens batch modal and requires explicit consent for AUTO_APPLY_ELIGIBLE mode", async () => {
    let batchRequest: BatchStartRequest | null = null;
    server.use(
      ...jobHandlers({ pages: [jobList([jobOne, jobTwo])] }),
      http.post("/api/automation/batches", async ({ request }) => {
        batchRequest = (await request.json()) as BatchStartRequest;
        const newBatch: BatchRun = {
          id: "batch-test-456",
          candidate_id: "cand-1",
          mode: batchRequest.mode,
          status: "QUEUED",
          total: batchRequest.job_ids.length,
          succeeded: 0,
          failed: 0,
          skipped: 0,
          uncertain: 0,
          created_at: new Date().toISOString(),
          started_at: null,
          finished_at: null,
        };
        return HttpResponse.json(newBatch, { status: 201 });
      }),
    );
    const user = userEvent.setup();
    await renderJobs();

    await user.click(screen.getByRole("button", { name: "Select jobs" }));
    await user.click(screen.getByRole("button", { name: /Select all on page/i }));

    const applyButton = screen.getByRole("button", { name: "Apply to selected (2)" });
    await user.click(applyButton);

    // Modal is open
    expect(
      screen.getByRole("dialog", { name: "Start batch application" }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/You are starting a batch for 2 selected jobs/i),
    ).toBeInTheDocument();

    // Switch mode to AUTO_APPLY_ELIGIBLE
    const modeSelect = screen.getByLabelText("Processing Mode");
    await user.selectOptions(modeSelect, "AUTO_APPLY_ELIGIBLE");

    expect(screen.getByText("Autonomous Submission Notice")).toBeInTheDocument();
    const startBatchBtn = screen.getByRole("button", { name: "Start Batch (2)" });
    expect(startBatchBtn).toBeDisabled();

    // Confirm consent
    const consentCheckbox = screen.getByRole("checkbox", {
      name: /I confirm and authorize autonomous submissions for this batch/i,
    });
    await user.click(consentCheckbox);
    expect(startBatchBtn).not.toBeDisabled();

    // Submit batch
    await user.click(startBatchBtn);

    // Dialog closes and notice appears with link to Automation
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });

    expect(
      screen.getByText(/Started batch run for 2 jobs in AUTO_APPLY_ELIGIBLE mode/i),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: /View batch runs in Automation/i }),
    ).toHaveAttribute("href", "/automation");

    // Verify sent payload
    expect(batchRequest).not.toBeNull();
    const req = batchRequest as unknown as BatchStartRequest;
    expect(req.job_ids).toEqual(["job-1", "job-2"]);
    expect(req.mode).toBe("AUTO_APPLY_ELIGIBLE");
  });
});
