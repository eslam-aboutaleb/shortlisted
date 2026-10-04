/**
 * The browser view and its interrupts (spec §42, §44, §75).
 *
 * The agent is driving a third party's form in a window the
 * candidate cannot normally see, so this screen has two jobs.
 * It has to say *where the run is* in words precise enough to
 * act on - "analyzing application question 7 of 14", never
 * "processing..." - and when the run stops, it has to say what
 * the site is asking for and hand the candidate the browser
 * rather than solve the interrupt itself (spec §91).
 */

import { describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { server } from "@/test/server";

import {
  applicationDetail,
  reviewPlan,
  reviewHandlers,
  type RecordedRequest,
} from "./msw";
import { FakeEventSource, renderAt, waitForRoute } from "./test-render";

/** A run that has filled three steps and is waiting for a person. */
const IN_FLIGHT = applicationDetail({
  status: "PREPARING",
  steps_filled: [0, 1, 2],
  fields_filled: ["f-role", "f-why", "f-salary"],
  attachments: ["resume-1"],
  screenshots: ["https://example.com/shot.png"],
  plan: reviewPlan(),
});

function browserHandlers(
  overrides: Parameters<typeof reviewHandlers>[0],
): ReturnType<typeof reviewHandlers> {
  return reviewHandlers(overrides);
}

/** The step checklist, as the candidate reads it. */
function checklist() {
  return screen.getByRole("region", { name: /progress/i });
}

describe("browser view", () => {
  it("shows the progress checklist with each step's state in words", async () => {
    server.use(...browserHandlers({ detail: IN_FLIGHT }));
    renderAt("/applications/app-1/browser");
    await waitForRoute("Browser Automation");

    const items = within(checklist())
      .getAllByRole("listitem")
      .map((item) => item.textContent ?? "");
    // Three milestones, one line per filled step, and the handover.
    expect(items).toHaveLength(7);
    expect(items[0]).toContain("Opened application");
    expect(items[0]).toContain("Done");
    expect(items[1]).toContain("Logged in");
    expect(items[1]).toContain("Done");
    expect(items[2]).toContain("Resume uploaded");
    expect(items[2]).toContain("Done");
    // One line per filled step, named by number rather than as a count.
    expect(items[3]).toContain("Step 1 complete");
    expect(items[5]).toContain("Step 3 complete");
    expect(items[6]).toContain("Waiting for review");
    expect(items[6]).toContain("Not started");
  });

  it("says what the agent is doing, not that it is processing", async () => {
    const plan = reviewPlan({
      fields: Array.from({ length: 14 }, (_, index) => ({
        field_id: `f-${index}`,
        label: `Question ${index + 1}`,
        kind: "TEXT",
        required: false,
        category: "technical",
        answer: "",
        origin: "NEEDS_USER" as const,
        confidence: 0,
        evidence_ids: [],
        resume_id: null,
        options: [],
        step_index: 0,
        section: null,
        note: null,
      })),
    });
    server.use(
      ...browserHandlers({
        detail: applicationDetail({
          status: "GENERATING_ANSWERS",
          plan,
          fields_filled: ["f-0", "f-1", "f-2", "f-3", "f-4", "f-5"],
        }),
      }),
    );
    renderAt("/applications/app-1/browser");
    await waitForRoute("Browser Automation");

    const status = await screen.findByRole("status", {
      name: /current activity/i,
    });
    expect(status).toHaveTextContent("Analyzing application question 7 of 14");
    // The generic phrase is the failure mode this screen exists to avoid.
    expect(screen.queryByText(/processing/i)).toBeNull();
    expect(screen.queryByText(/please wait/i)).toBeNull();
  });

  it("names the interrupt and what the site is asking for", async () => {
    server.use(
      ...browserHandlers({
        detail: applicationDetail({
          status: "BLOCKED",
          pause: {
            kind: "ENGINE_DETECTED",
            reason: "OTP_REQUIRED",
            prompt: "The site is requesting: OTP",
            resume_token: "token-1",
            step_index: 1,
            url: "https://vendor.example/apply",
            context: {},
          },
          plan: reviewPlan(),
        }),
      }),
    );
    renderAt("/applications/app-1/browser");
    await waitForRoute("Browser Automation");

    const interrupt = await screen.findByRole("region", {
      name: /user action required/i,
    });
    expect(
      within(interrupt).getByText("The site is requesting: OTP"),
    ).toBeInTheDocument();
    // The reason in the engine's own vocabulary, plus what it means.
    expect(within(interrupt).getByText(/one-time code/i)).toBeInTheDocument();
    expect(within(interrupt).getByText(/the agent will not/i)).toBeInTheDocument();
  });

  it("surfaces the browser to the candidate instead of solving the interrupt", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(
      ...browserHandlers({
        recorded,
        detail: applicationDetail({
          status: "BLOCKED",
          pause: {
            kind: "ENGINE_DETECTED",
            reason: "OTP_REQUIRED",
            prompt: "The site is requesting: OTP",
            resume_token: "token-1",
            step_index: 1,
            url: "https://vendor.example/apply",
            context: {},
          },
          plan: reviewPlan(),
        }),
      }),
    );
    const user = userEvent.setup();
    renderAt("/applications/app-1/browser");
    await waitForRoute("Browser Automation");

    const interrupt = await screen.findByRole("region", {
      name: /user action required/i,
    });
    await user.click(
      within(interrupt).getByRole("button", { name: /continue in browser/i }),
    );

    await waitFor(() =>
      expect(recorded.some((call) => call.path.endsWith("/pause"))).toBe(true),
    );
    expect(await screen.findByText(/the browser window is open/i)).toBeInTheDocument();
  });

  it("resumes the run with the token the pause minted", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(
      ...browserHandlers({
        recorded,
        detail: applicationDetail({
          status: "BLOCKED",
          pause: {
            kind: "ENGINE_DETECTED",
            reason: "OTP_REQUIRED",
            prompt: "The site is requesting: OTP",
            resume_token: "token-1",
            step_index: 1,
            url: "https://vendor.example/apply",
            context: {},
          },
          plan: reviewPlan(),
        }),
      }),
    );
    const user = userEvent.setup();
    renderAt("/applications/app-1/browser");
    await waitForRoute("Browser Automation");

    await user.click(await screen.findByRole("button", { name: /continue in browser/i }));
    await user.click(await screen.findByRole("button", { name: /i have finished/i }));

    await waitFor(() =>
      expect(recorded.some((call) => call.path.endsWith("/resume"))).toBe(true),
    );
    const resume = recorded.find((call) => call.path.endsWith("/resume"))!;
    // The token is the one the pause minted; a resume without it is refused.
    expect(resume.body).toMatchObject({ token: "token-1" });
  });

  it("says plainly that it cannot mark a run failed itself", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(...browserHandlers({ recorded }));
    renderAt("/applications/app-1/browser");
    await waitForRoute("Browser Automation");

    const controls = await screen.findByRole("region", { name: /controls/i });
    const markFailed = within(controls).getByRole("button", {
      name: /mark as failed/i,
    });
    expect(markFailed).toBeDisabled();
    expect(within(controls).getByText(/the api has no endpoint/i)).toBeInTheDocument();
    // Nothing was called to find that out.
    expect(recorded).toEqual([]);
  });

  it("updates from the event stream without a reload", async () => {
    server.use(
      ...browserHandlers({
        detail: applicationDetail({
          status: "GENERATING_ANSWERS",
          plan: reviewPlan({
            fields: Array.from({ length: 14 }, (_, index) => ({
              field_id: `f-${index}`,
              label: `Question ${index + 1}`,
              kind: "TEXT",
              required: false,
              category: "technical",
              answer: "",
              origin: "NEEDS_USER" as const,
              confidence: 0,
              evidence_ids: [],
              resume_id: null,
              options: [],
              step_index: 0,
              section: null,
              note: null,
            })),
          }),
          fields_filled: ["f-0"],
        }),
      }),
    );
    renderAt("/applications/app-1/browser");
    await waitForRoute("Browser Automation");
    await screen.findByText("Analyzing application question 2 of 14");

    FakeEventSource.latest().emit({
      name: "application.status_changed",
      occurred_at: "2026-10-03T09:00:00Z",
      candidate_id: "candidate-1",
      application_id: "app-1",
      payload: {
        event: "FIELDS_FILLED",
        previous: "GENERATING_ANSWERS",
        current: "GENERATING_ANSWERS",
        fields_filled: 9,
      },
    });

    await waitFor(() =>
      expect(
        screen.getByText("Analyzing application question 10 of 14"),
      ).toBeInTheDocument(),
    );
  });

  it("ignores events belonging to another application", async () => {
    server.use(
      ...browserHandlers({
        detail: applicationDetail({
          status: "GENERATING_ANSWERS",
          plan: reviewPlan(),
          fields_filled: ["f-0"],
        }),
      }),
    );
    renderAt("/applications/app-1/browser");
    await waitForRoute("Browser Automation");
    await screen.findByText("Analyzing application question 2 of 4");

    FakeEventSource.latest().emit({
      name: "application.status_changed",
      occurred_at: "2026-10-03T09:00:00Z",
      candidate_id: "candidate-1",
      application_id: "app-999",
      payload: { current: "READY_FOR_REVIEW", previous: "PREPARING" },
    });

    // Still the other application's count: a stream frame is not
    // this application's state until it says so.
    expect(screen.getByText("Analyzing application question 2 of 4")).toBeInTheDocument();
  });

  it("presents an uncertain submission as needing the candidate", async () => {
    server.use(
      ...browserHandlers({
        detail: applicationDetail({
          status: "SUBMISSION_UNCERTAIN",
          plan: reviewPlan(),
          steps_filled: [0],
          attachments: ["resume-1"],
        }),
      }),
    );
    renderAt("/applications/app-1/browser");
    await waitForRoute("Browser Automation");

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/submission uncertain/i);
    expect(alert).toHaveTextContent(/confirm with the company/i);
    // Never presented as sent.
    expect(screen.queryByText(/application received/i)).toBeNull();
  });
});
