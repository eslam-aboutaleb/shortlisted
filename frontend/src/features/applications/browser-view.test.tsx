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

import { afterEach, beforeAll, describe, expect, it } from "vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";

import { server } from "@/test/server";
import { FakeEventStream, resetEventStreams, stubEventStream } from "@/test/stream";
import type { StartResponse } from "@/lib/api";

import {
  applicationDetail,
  reviewPlan,
  reviewHandlers,
  transitionResponse,
  type RecordedRequest,
} from "./msw";
import { renderAt, waitForRoute } from "./test-render";

/**
 * A run that has filled three steps and is waiting for a person.
 *
 * A factory, not a constant: a transition the fixture answers rewrites
 * the detail it holds - the status moves and, when the run is released,
 * the screenshots and filled steps go with it - so a shared object would
 * leak one test's transition into the next one's starting state. That
 * is exactly how a screenshot assertion passes for the wrong reason.
 */
const inFlight = (): StartResponse =>
  applicationDetail({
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

/**
 * The stream the browser view opened, once it has opened it.
 *
 * Two streams are live on this screen: the shell's own agent status, which
 * carries no event filter, and this page's, whose URL carries one. Selecting
 * by the filter is what keeps a frame meant for the run off the header's
 * status and the other way round.
 */
async function viewStream(): Promise<FakeEventStream> {
  await waitFor(() =>
    expect(FakeEventStream.opened("events=").length).toBeGreaterThan(0),
  );
  const stream = FakeEventStream.latestOpened("events=");
  if (!stream) throw new Error("no filtered event stream was opened");
  return stream;
}

/**
 * Deliver one frame to the browser view's stream.
 *
 * The stream is read off the socket on a later tick than the write, so the
 * frame is given room to be parsed before the test looks at the screen -
 * otherwise every assertion below would be a race against the reader.
 */
async function emitEvent(payload: Record<string, unknown>) {
  const stream = await viewStream();
  await act(async () => {
    stream.emit(payload);
    for (let tick = 0; tick < 20; tick += 1) await Promise.resolve();
  });
}

beforeAll(() => {
  // The hook opens the stream with `fetch`, because `EventSource` cannot send
  // the credential the API asks for, so the double is a streaming `Response`
  // rather than an `EventSource` stand-in.
  stubEventStream();
});

afterEach(() => {
  resetEventStreams();
});

describe("browser view", () => {
  it("shows the progress checklist with each step's state in words", async () => {
    server.use(...browserHandlers({ detail: inFlight() }));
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
        draft: "",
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

  it("records the failure with the server and reports the status the server sent", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(...browserHandlers({ recorded, detail: inFlight() }));
    const user = userEvent.setup();
    renderAt("/applications/app-1/browser");
    await waitForRoute("Browser Automation");

    const controls = await screen.findByRole("region", { name: /controls/i });
    const markFailed = within(controls).getByRole("button", {
      name: /mark as failed/i,
    });
    expect(markFailed).toBeEnabled();

    await user.click(markFailed);

    // The endpoint is there and the press reached it: one POST, to the
    // path the API declares, with the empty body the optional reason
    // makes legal.
    await waitFor(() =>
      expect(recorded.some((call) => call.path.endsWith("/fail"))).toBe(true),
    );
    expect(recorded).toHaveLength(1);
    expect(recorded[0]).toMatchObject({
      method: "POST",
      path: "/api/applications/app-1/fail",
      body: {},
    });

    // And the status shown is the server's own, not a prediction: the
    // fixture moved the detail to FAILED, so the badge must too.
    const status = screen.getByRole("status", { name: /current activity/i });
    await waitFor(() => expect(status).toHaveTextContent("Failed"));
    expect(await screen.findByText("Marked as failed")).toBeInTheDocument();
  });

  it("shows the failure in flight rather than answering before the server does", async () => {
    const recorded: RecordedRequest[] = [];
    let release: (() => void) | null = null;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    server.use(
      // MSW answers with the *last* matching handler in the list, so
      // this has to come before the fixture's own: it records the
      // request the moment it arrives and holds the answer until the
      // test lets go, which is what makes the in-flight state
      // observable rather than a race that happens to pass.
      http.post("/api/applications/app-1/fail", async ({ request }) => {
        recorded.push({
          method: "POST",
          path: "/api/applications/app-1/fail",
          body: await request.json(),
        });
        await gate;
        return HttpResponse.json(transitionResponse({ event: "fail", status: "FAILED" }));
      }),
      ...browserHandlers({ recorded, detail: inFlight() }),
    );
    const user = userEvent.setup();
    renderAt("/applications/app-1/browser");
    await waitForRoute("Browser Automation");

    await user.click(
      within(await screen.findByRole("region", { name: /controls/i })).getByRole(
        "button",
        { name: /mark as failed/i },
      ),
    );

    // In flight: the request is out, the control says so, and no
    // outcome has been invented for a response that has not arrived.
    const busy = await screen.findByRole("button", { name: /recording/i });
    expect(busy).toBeDisabled();
    expect(recorded).toHaveLength(1);
    expect(screen.queryByText("Marked as failed")).not.toBeInTheDocument();
    expect(screen.getByRole("status", { name: /current activity/i })).toHaveTextContent(
      "Opening the application form and filling it",
    );

    release!();
    await waitFor(() => expect(screen.getByText("Marked as failed")).toBeInTheDocument());
    // The outcome carries the status the answer named, not the status
    // the button implied.
    expect(
      screen.getByText("Marked as failed").closest("[role='status']"),
    ).toHaveTextContent("The application is now Failed");
  });

  it("sends the reason the candidate typed, and nothing when they typed none", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(...browserHandlers({ recorded, detail: inFlight() }));
    const user = userEvent.setup();
    renderAt("/applications/app-1/browser");
    await waitForRoute("Browser Automation");

    await user.type(
      await screen.findByLabelText(/what happened/i),
      "The vendor's form rejected the resume upload",
    );
    await user.click(screen.getByRole("button", { name: /mark as failed/i }));

    await waitFor(() => expect(recorded).toHaveLength(1));
    expect(recorded[0]!.body).toEqual({
      reason: "The vendor's form rejected the resume upload",
    });
    // The reason is echoed back from the recorded response, so the
    // candidate can see what the server stored rather than what they
    // think they typed.
    expect(await screen.findByText(/vendor's form rejected/i)).toBeInTheDocument();
  });

  it("says exactly what the backend said when it refuses to fail the run", async () => {
    server.use(
      ...browserHandlers({
        detail: inFlight(),
        transition: {
          fail: {
            refusal: {
              status: 422,
              code: "permanent",
              detail:
                "illegal transition for application: cannot apply fail while in SKIPPED",
            },
          },
        },
      }),
    );
    const user = userEvent.setup();
    renderAt("/applications/app-1/browser");
    await waitForRoute("Browser Automation");

    await user.click(await screen.findByRole("button", { name: /mark as failed/i }));

    const alert = await within(
      screen.getByRole("region", { name: /controls/i }),
    ).findByRole("alert");
    expect(alert).toHaveTextContent(
      "illegal transition for application: cannot apply fail while in SKIPPED",
    );
    // A refusal is never replaced by a generic apology: the detail the
    // backend gave is the only part the candidate could act on.
    expect(alert).not.toHaveTextContent(/something went wrong/i);
    // And it is not dressed as a status change either.
    expect(screen.queryByText("Marked as failed")).not.toBeInTheDocument();
  });

  it("presents an already-failed run as an answer, never as a failure", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(
      ...browserHandlers({
        recorded,
        detail: applicationDetail({ status: "FAILED", plan: reviewPlan() }),
      }),
    );
    const user = userEvent.setup();
    renderAt("/applications/app-1/browser");
    await waitForRoute("Browser Automation");

    // The control is still offered, and says what pressing it means.
    expect(screen.getByRole("button", { name: /mark as failed/i })).toBeEnabled();
    expect(screen.getByText(/already recorded as failed/i)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /mark as failed/i }));

    await waitFor(() => expect(recorded).toHaveLength(1));
    expect(await screen.findByText("Already failed")).toBeInTheDocument();
    // `changed: false` is the API's answer to the same question twice.
    // Painting it red would tell the candidate that pressing a button
    // twice is dangerous, which is the opposite of what it means. The
    // alert already on screen is the *run's* own advice about a failed
    // application, not this control's answer.
    expect(
      within(screen.getByRole("region", { name: /controls/i })).queryByRole("alert"),
    ).not.toBeInTheDocument();
    expect(
      screen
        .getAllByRole("alert")
        .find((alert) => /the run failed/i.test(alert.textContent ?? "")),
    ).toHaveTextContent(/the run failed/i);
    expect(screen.getByText(/idempotent answer/i)).toBeInTheDocument();
    expect(screen.getByText(/nothing changed/i)).toBeInTheDocument();
  });

  it("offers no failure control outside Review and submit, and says why", async () => {
    server.use(
      ...browserHandlers({
        detail: applicationDetail({
          status: "PREPARING",
          mode: "PREPARE_ONLY",
          plan: reviewPlan(),
        }),
      }),
    );
    renderAt("/applications/app-1/browser");
    await waitForRoute("Browser Automation");

    const controls = await screen.findByRole("region", { name: /controls/i });
    // Hidden rather than shown-and-refused: the backend answers 422
    // for this mode, and a button that always fails is worse than none.
    expect(
      within(controls).queryByRole("button", { name: /mark as failed/i }),
    ).not.toBeInTheDocument();
    const explanation = within(controls).getByRole("status");
    expect(explanation).toHaveTextContent(/prepare only/i);
    expect(explanation).toHaveTextContent(/only review and submit runs may fail/i);
  });

  it("offers no failure control from a status the lifecycle cannot fail", async () => {
    server.use(
      ...browserHandlers({
        detail: applicationDetail({ status: "SUBMITTED", plan: reviewPlan() }),
      }),
    );
    renderAt("/applications/app-1/browser");
    await waitForRoute("Browser Automation");

    const controls = await screen.findByRole("region", { name: /controls/i });
    expect(
      within(controls).queryByRole("button", { name: /mark as failed/i }),
    ).not.toBeInTheDocument();
    // The absence is explained in the status the run is actually in,
    // so it reads as a lifecycle decision rather than a dead screen.
    expect(within(controls).getByRole("status")).toHaveTextContent(
      /no such step from here/i,
    );
  });

  it("keeps the screenshot link until the run is released, and says when it is", async () => {
    server.use(...browserHandlers({ detail: inFlight() }));
    const user = userEvent.setup();
    renderAt("/applications/app-1/browser");
    await waitForRoute("Browser Automation");

    const evidence = await screen.findByRole("region", { name: /run evidence/i });
    expect(
      within(evidence).getByRole("link", { name: /screenshot of the application form/i }),
    ).toHaveAttribute("href", "https://example.com/shot.png");

    await user.click(screen.getByRole("button", { name: /mark as failed/i }));
    await waitFor(() => expect(screen.getByText("Marked as failed")).toBeInTheDocument());

    // A screenshot is minted from the run the browser is holding, and
    // failing the run closes that browser and drops the entry. A link
    // left on screen would be a promise the backend cannot keep.
    const after = screen.getByRole("region", { name: /run evidence/i });
    expect(within(after).queryByRole("link")).not.toBeInTheDocument();
    expect(after).toHaveTextContent(/browser was closed and released/i);
  });

  it("moves the failure control with a live status frame", async () => {
    server.use(
      ...browserHandlers({
        detail: applicationDetail({ status: "SUBMITTED", plan: reviewPlan() }),
      }),
    );
    renderAt("/applications/app-1/browser");
    await waitForRoute("Browser Automation");

    // Nothing to fail from SUBMITTED, and the screen says so.
    const controls = screen.getByRole("region", { name: /controls/i });
    expect(
      within(controls).queryByRole("button", { name: /mark as failed/i }),
    ).not.toBeInTheDocument();

    // The same screen, told by the stream that the status is now
    // review-ready: the control appears without a reload, because the
    // affordance is derived from the merged status rather than from
    // whatever the first fetch happened to return.
    await emitEvent({
      name: "application.status_changed",
      occurred_at: "2026-10-03T09:00:00Z",
      candidate_id: "candidate-1",
      application_id: "app-1",
      payload: { current: "READY_FOR_REVIEW", previous: "SUBMITTING" },
    });

    await waitFor(() =>
      expect(
        within(controls).getByRole("button", { name: /mark as failed/i }),
      ).toBeEnabled(),
    );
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
              draft: "",
            })),
          }),
          fields_filled: ["f-0"],
        }),
      }),
    );
    renderAt("/applications/app-1/browser");
    await waitForRoute("Browser Automation");
    await screen.findByText("Analyzing application question 2 of 14");

    await emitEvent({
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

    await emitEvent({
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

    const alert = (
      await screen.findByText("Submission uncertain", { selector: "p" })
    ).closest('[role="alert"]');
    expect(alert).toHaveTextContent(/submission uncertain/i);
    expect(alert).toHaveTextContent(/confirm with the company/i);
    // Never presented as sent.
    expect(screen.queryByText(/application received/i)).toBeNull();
  });
});
