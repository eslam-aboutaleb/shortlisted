/**
 * Applications list (spec §34, §75).
 *
 * The list is the funnel's entry point: every application
 * with its status, mode, attempt and dates, filterable by
 * status, with the three states a page can be in — loading,
 * empty, error — each rendered honestly.
 *
 * Company, title, fit score and salary are *not* shown: the
 * Plan 09 list endpoint returns the application summary, and
 * job detail arrives with the Plan 06 jobs API. Showing a
 * column the API cannot fill would be inventing data, which
 * the truthfulness rule (spec §16) forbids.
 */

import { describe, expect, it } from "vitest";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";

import { server } from "@/test/server";

import { applicationHandlers, applicationList, applicationSummary, problem } from "./msw";
import { renderAt, waitForRoute } from "./test-render";

const APPLICATIONS = applicationList([
  applicationSummary({
    id: "app-1",
    status: "READY_FOR_REVIEW",
    created_at: "2026-10-01T09:00:00Z",
    updated_at: "2026-10-03T09:05:00Z",
  }),
  applicationSummary({
    id: "app-2",
    status: "SUBMITTED",
    created_at: "2026-10-02T09:00:00Z",
    updated_at: "2026-10-02T11:30:00Z",
  }),
  applicationSummary({
    id: "app-3",
    status: "FAILED",
    blocked_reason: "The vendor refused the submission.",
    created_at: "2026-10-01T09:00:00Z",
    updated_at: "2026-10-01T09:20:00Z",
  }),
]);

describe("applications page", () => {
  it("lists every application with status, mode, attempt and applied date", async () => {
    server.use(...applicationHandlers({ list: APPLICATIONS }));
    renderAt("/applications");
    await waitForRoute("Applications");

    const rows = screen.getAllByRole("row");
    // Header + three applications.
    expect(rows).toHaveLength(4);

    const first = rows[1]!;
    expect(within(first).getByText("Ready for review")).toBeInTheDocument();
    expect(within(first).getByText("Review and submit")).toBeInTheDocument();
    expect(within(first).getByText("1")).toBeInTheDocument();
    // Applied and Updated are different columns with different
    // dates, so neither assertion can be satisfied by the other.
    expect(within(first).getByText("Oct 1, 2026")).toBeInTheDocument();
    expect(within(first).getByText("Oct 3, 2026")).toBeInTheDocument();
  });

  it("conveys status by label, never by colour alone", async () => {
    server.use(...applicationHandlers({ list: APPLICATIONS }));
    renderAt("/applications");
    await waitForRoute("Applications");

    // Every status is text; a failed application names its reason.
    expect(screen.getByText("Ready for review")).toBeInTheDocument();
    expect(screen.getByText("Submitted")).toBeInTheDocument();
    expect(screen.getByText("Failed")).toBeInTheDocument();
    expect(screen.getByText("The vendor refused the submission.")).toBeInTheDocument();
  });

  it("links each row to its review screen", async () => {
    server.use(...applicationHandlers({ list: APPLICATIONS }));
    renderAt("/applications");
    await waitForRoute("Applications");

    const review = await screen.findByRole("link", { name: /review app-1/i });
    expect(review).toHaveAttribute("href", "/applications/app-1/review");
  });

  it("filters the list by status", async () => {
    server.use(...applicationHandlers({ list: APPLICATIONS }));
    const user = userEvent.setup();
    renderAt("/applications");
    await waitForRoute("Applications");

    const filter = screen.getByRole("combobox", { name: /filter by status/i });
    await user.click(filter);
    const failed = await screen.findByRole("option", { name: /^failed/i });
    await user.click(failed);

    expect(await screen.findByText("Failed")).toBeInTheDocument();
    expect(screen.queryByText("Ready for review")).not.toBeInTheDocument();
    expect(screen.queryByText("Submitted")).not.toBeInTheDocument();
    expect(screen.getAllByRole("row")).toHaveLength(2);
  });

  it("filters the list by status from the keyboard", async () => {
    server.use(...applicationHandlers({ list: APPLICATIONS }));
    const user = userEvent.setup();
    renderAt("/applications");
    await waitForRoute("Applications");

    const filter = screen.getByRole("combobox", { name: /filter by status/i });
    filter.focus();
    // The list opens on an arrow key, with "All statuses"
    // highlighted; three downs reaches the failed option.
    await user.keyboard("{ArrowDown}{ArrowDown}{ArrowDown}{ArrowDown}{Enter}");

    expect(await screen.findByText("Failed")).toBeInTheDocument();
    expect(screen.queryByText("Submitted")).not.toBeInTheDocument();
  });

  it("shows an empty state when the candidate has no applications", async () => {
    server.use(...applicationHandlers({ list: applicationList([]) }));
    renderAt("/applications");
    await waitForRoute("Applications");

    expect(screen.getByText(/no applications/i)).toBeInTheDocument();
  });

  it("shows a loading state while the list is in flight, and clears it", async () => {
    let release: (() => void) | null = null;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    let requests = 0;
    server.use(
      http.get("/api/applications", async () => {
        requests += 1;
        await gate;
        return HttpResponse.json(APPLICATIONS);
      }),
    );
    renderAt("/applications");

    // The page's own loading state, which names what is loading.
    // The lazy-chunk fallback is labelled "Loading", so this
    // cannot be satisfied by the Suspense boundary.
    const loading = await screen.findByText(/loading applications/i);
    expect(loading.closest("[role=status]")).not.toBeNull();
    // Still in flight: no row has been rendered yet.
    expect(screen.queryAllByRole("row")).toHaveLength(0);

    release!();
    await waitForRoute("Applications");

    expect(requests).toBe(1);
    expect(screen.queryByText(/loading applications/i)).not.toBeInTheDocument();
    expect(screen.getAllByRole("row")).toHaveLength(4);
  });

  it("names the reason an error occurred", async () => {
    server.use(
      ...applicationHandlers({
        list: applicationList([]),
        listStatus: 500,
      }),
    );
    renderAt("/applications");
    await waitForRoute("Applications");

    expect(screen.getByText(/something went wrong/i)).toBeInTheDocument();
    expect(screen.getByText(/the application list failed/i)).toBeInTheDocument();
    // An error is not an empty list: the two states must not blur.
    expect(screen.queryByText(/no applications/i)).not.toBeInTheDocument();
  });

  it("maps a not-implemented endpoint to an honest state", async () => {
    server.use(
      http.get("/api/applications", () =>
        problem(
          501,
          "not_implemented",
          "GET /api/applications is declared but not yet implemented.",
        ),
      ),
    );
    renderAt("/applications");
    await waitForRoute("Applications");

    expect(screen.getByText(/not available yet/i)).toBeInTheDocument();
    expect(screen.getByText(/declared but not yet implemented/i)).toBeInTheDocument();
    // Honest about what is missing: not "no applications",
    // which would claim the candidate has never applied.
    expect(screen.queryByText(/no applications/i)).not.toBeInTheDocument();
    expect(screen.queryAllByRole("row")).toHaveLength(0);
  });

  it("never presents an uncertain submission as applied", async () => {
    server.use(
      ...applicationHandlers({
        list: applicationList([
          applicationSummary({ id: "app-9", status: "SUBMISSION_UNCERTAIN" }),
          applicationSummary({ id: "app-8", status: "SUBMITTED" }),
        ]),
      }),
    );
    renderAt("/applications");
    await waitForRoute("Applications");

    const uncertain = screen.getByRole("row", { name: /app-9|uncertain/i });
    expect(within(uncertain).getByText("Submission uncertain")).toBeInTheDocument();
    expect(within(uncertain).getByText(/confirm with the company/i)).toBeInTheDocument();

    // The row that really was submitted still says so, so the
    // distinction is in the data and not in every row reading
    // "needs you".
    const submitted = screen.getByRole("row", { name: /app-8|submitted/i });
    expect(within(submitted).getByText("Submitted")).toBeInTheDocument();
    expect(within(submitted).queryByText(/confirm with the company/i)).toBeNull();
  });
});
