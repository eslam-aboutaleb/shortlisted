/**
 * The application review screen (spec §41, §53).
 *
 * This is the screen the whole product exists for: the agent
 * has filled an ATS form and the candidate decides whether it
 * goes out. Everything asserted here serves that decision —
 * what each answer is, where it came from, what is still
 * missing, and the fact that nothing leaves without a human
 * pressing Submit on a form the backend also re-checks.
 */

import { describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http } from "msw";

import { server } from "@/test/server";

import {
  answer,
  answersResponse,
  applicationDetail,
  field,
  plan,
  problem,
  reviewHandlers,
  reviewPlan,
  type RecordedRequest,
} from "./msw";
import { renderAt, waitForRoute } from "./test-render";

/** Answers that satisfy the two fields only the candidate may answer. */
const CANDIDATE_ANSWERS = answersResponse("app-1", [
  answer({
    id: "a-salary",
    field_id: "f-salary",
    question_text: "Desired salary",
    value: "220000 EGP per year",
    origin: "MANUAL",
    edited_by_user: true,
  }),
  answer({
    id: "a-auth",
    field_id: "f-auth",
    question_text: "Are you authorized to work in this country?",
    value: "Yes",
    origin: "MANUAL",
    edited_by_user: true,
  }),
]);

/** Everything the plan needs, plus the answers the candidate gave. */
function readyHandlers(recorded?: RecordedRequest[]) {
  return reviewHandlers({
    detail: applicationDetail({ plan: reviewPlan() }),
    answers: CANDIDATE_ANSWERS,
    recorded,
  });
}

/** Choose the EEO and legal disposition the submit call records. */
async function confirmEeo(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("radio", { name: /prefer not to answer/i }));
}

describe("application review screen", () => {
  it("names the job and the company", async () => {
    server.use(...readyHandlers());
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    expect(screen.getByText("Example Inc")).toBeInTheDocument();
    expect(screen.getByText(/ready for review/i)).toBeInTheDocument();
  });

  it("offers a resume selector with a View action", async () => {
    server.use(...readyHandlers());
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    const selector = await screen.findByRole("combobox", {
      name: /resume/i,
    });
    expect(selector).toHaveTextContent("Original CV");
    expect(screen.getByRole("button", { name: /^view resume$/i })).toBeEnabled();
  });

  it("shows each answer with its origin badge and its source line", async () => {
    server.use(...readyHandlers());
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    const table = await screen.findByRole("table", {
      name: /application fields/i,
    });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(4);

    // A fact read out of the CV says so.
    const role = within(table).getByText("Current title").closest("tr")!;
    expect(within(role).getByText("✓ CV Fact")).toBeInTheDocument();
    expect(within(role).getByText("Backend Engineer")).toBeInTheDocument();

    // A generated answer names every fact it was written from,
    // so the candidate can check the derivation rather than trust it.
    const generated = within(table).getByText("Why this role").closest("tr")!;
    expect(within(generated).getByText("Generated")).toBeInTheDocument();
    const source = within(generated).getByText(/^Generated from:/);
    expect(source).toHaveTextContent("Python/FastAPI experience");
    expect(source).toHaveTextContent("RAG project");
    expect(source).toHaveTextContent("GCP experience");
    expect(source).toHaveTextContent("Job requirements");
  });

  it("marks an answer the candidate typed as their own", async () => {
    server.use(...readyHandlers());
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    const table = await screen.findByRole("table", {
      name: /application fields/i,
    });
    const salary = within(table).getByText("Desired salary").closest("tr")!;
    expect(within(salary).getByText(/^you$/i)).toBeInTheDocument();
    expect(within(salary).getByText(/^typed by you$/i)).toBeInTheDocument();
  });

  it("offers an Edit action on every answer", async () => {
    server.use(...readyHandlers());
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    const table = await screen.findByRole("table", {
      name: /application fields/i,
    });
    expect(within(table).getAllByRole("button", { name: /^edit/i })).toHaveLength(4);
  });

  it("shows the readiness checklist and what is still missing", async () => {
    server.use(...reviewHandlers({ recorded: [] }));
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    const panel = await screen.findByRole("region", {
      name: /application readiness/i,
    });
    expect(within(panel).getByText("All required fields answered")).toBeInTheDocument();
    expect(
      within(panel).getByText(/2 required field\(s\) have no answer: Desired salary/),
    ).toBeInTheDocument();
    expect(
      within(panel).getByText(/2 required field\(s\) need your decision/),
    ).toBeInTheDocument();
    // A failing check is named as failing, in text. Two fail here:
    // nothing is answered, and the two required fields are the
    // candidate's to decide. Grounding passes vacuously - there is
    // nothing ungrounded yet - which is why the count is not three.
    expect(within(panel).getAllByText("Not met")).toHaveLength(2);
    expect(within(panel).getAllByText("Met")).toHaveLength(3);
  });

  it("will not let the system supply a salary the candidate never gave", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(
      ...reviewHandlers({
        answers: answersResponse("app-1", [
          // A generated salary: grounded in nothing, and the model
          // has no business stating what the candidate will accept.
          answer({
            id: "a-salary",
            field_id: "f-salary",
            question_text: "Desired salary",
            value: "220000 EGP per year",
            origin: "GENERATED",
            edited_by_user: false,
          }),
          answer({
            id: "a-auth",
            field_id: "f-auth",
            question_text: "Are you authorized to work in this country?",
            value: "Yes",
            origin: "MANUAL",
            edited_by_user: true,
          }),
        ]),
        recorded,
      }),
    );
    const user = userEvent.setup();
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);
    await confirmEeo(user);

    const panel = screen.getByRole("region", { name: /application readiness/i });
    expect(
      within(panel).getByText(/must be yours \(salary, EEO, legal or a checkbox\)/),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /submit application/i })).toBeDisabled();

    await user.click(screen.getByRole("button", { name: /submit application/i }));
    expect(recorded).toEqual([]);
  });

  it("lists the plan's warnings", async () => {
    server.use(...readyHandlers());
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    const warnings = await screen.findByRole("region", { name: /warnings/i });
    expect(
      within(warnings).getByText("Work authorization requires confirmation."),
    ).toBeInTheDocument();
  });

  it("refuses to submit while readiness is incomplete, and calls nothing", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(...reviewHandlers({ recorded }));
    const user = userEvent.setup();
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    const submit = await screen.findByRole("button", {
      name: /submit application/i,
    });
    expect(submit).toBeDisabled();
    expect(screen.getByRole("alert")).toHaveTextContent(/not ready to submit/i);

    // Clicking a disabled button must not reach the network: the
    // recorded array is the proof, not the absence of an error.
    await user.click(submit);
    await user.click(submit);
    expect(recorded).toEqual([]);

    // Nor does the page navigating, re-rendering, or the stream
    // arriving produce a submit.
    await waitFor(() => expect(screen.getAllByRole("row").length).toBeGreaterThan(0));
    expect(recorded).toEqual([]);
  });

  it("submits only after readiness is complete and Submit is pressed", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(...readyHandlers(recorded));
    const user = userEvent.setup();
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    // The EEO and legal disposition is a decision, so it starts
    // unchosen and Submit stays shut until it is made.
    await confirmEeo(user);
    const submit = screen.getByRole("button", {
      name: /submit application/i,
    });
    expect(submit).toBeEnabled();
    // Ready does not submit: the recorded log is still empty.
    expect(recorded).toEqual([]);

    await user.click(submit);

    await waitFor(() => expect(recorded).toHaveLength(2));
    expect(recorded[0]).toMatchObject({
      method: "POST",
      path: "/api/applications/app-1/approve",
    });
    expect(recorded[1]).toMatchObject({
      method: "POST",
      path: "/api/applications/app-1/submit",
    });
    // The decision travels with the submit itself (spec §53): an
    // approval recorded by an earlier call cannot authorise it.
    expect(recorded[1]!.body).toMatchObject({
      approval: { approved: true, eeo_legal: "prefer_not_to_answer" },
    });
    expect(await screen.findByText(/submitted/i)).toBeInTheDocument();
  });

  it("says exactly what the backend said when it refuses the submit", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(
      ...reviewHandlers({
        answers: CANDIDATE_ANSWERS,
        recorded,
        submitRefusal: {
          status: 409,
          code: "permanent",
          detail:
            "the pre-submission checklist failed: resume_uploaded, answers_grounded",
          rule: "submission.checklist",
        },
      }),
    );
    const user = userEvent.setup();
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);
    await confirmEeo(user);
    await user.click(screen.getByRole("button", { name: /submit application/i }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      /the pre-submission checklist failed: resume_uploaded, answers_grounded/,
    );
    expect(alert).toHaveTextContent("submission.checklist");
    // A refusal is not a submission.
    expect(screen.queryByText(/application received/i)).not.toBeInTheDocument();
  });

  it("presents an uncertain submission as needing the candidate", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(
      ...reviewHandlers({
        answers: CANDIDATE_ANSWERS,
        recorded,
        submitResult: {
          status: "SUBMISSION_UNCERTAIN",
          submitted: false,
          confirmation: null,
        },
      }),
    );
    const user = userEvent.setup();
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);
    await confirmEeo(user);
    await user.click(screen.getByRole("button", { name: /submit application/i }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/submission uncertain/i);
    expect(alert).toHaveTextContent(/confirm with the company/i);
    // Never "applied": the proof did not come back.
    expect(screen.queryByText(/application received/i)).not.toBeInTheDocument();
  });

  it("cannot be submitted from the keyboard either", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(...reviewHandlers({ recorded }));
    const user = userEvent.setup();
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    const submit = await screen.findByRole("button", {
      name: /submit application/i,
    });
    expect(submit).toBeDisabled();
    // A disabled button is not focusable, so a keyboard user cannot
    // even put focus on it - the gate is structural, not advisory.
    submit.focus();
    expect(submit).not.toHaveFocus();

    // Walk the whole tab order and activate whatever takes focus.
    for (let index = 0; index < 40; index += 1) {
      await user.tab();
    }
    await user.keyboard("{Enter} ");
    expect(recorded).toEqual([]);
    expect(screen.getByRole("button", { name: /submit application/i })).toBeDisabled();
  });

  it("opens Submit only once the EEO disposition is chosen with the keyboard", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(...readyHandlers(recorded));
    const user = userEvent.setup();
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    expect(screen.getByRole("button", { name: /submit application/i })).toBeDisabled();

    const first = await screen.findByRole("radio", {
      name: /prefer not to answer/i,
    });
    first.focus();
    await user.keyboard(" ");
    expect(screen.getByRole("radio", { name: /prefer not to answer/i })).toBeChecked();
    expect(screen.getByRole("button", { name: /submit application/i })).toBeEnabled();
    // Open is not the same as sent.
    expect(recorded).toEqual([]);
  });

  it("saves a draft without submitting anything", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(...readyHandlers(recorded));
    const user = userEvent.setup();
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    await user.click(screen.getByRole("button", { name: /save draft/i }));
    await waitFor(() =>
      expect(recorded.some((call) => call.method === "PUT")).toBe(true),
    );
    expect(recorded.some((call) => call.path.endsWith("/submit"))).toBe(false);
  });

  it("names the reason the application could not be loaded", async () => {
    server.use(
      http.get("/api/applications/:id", () =>
        problem(
          404,
          "not_found",
          "No application with id app-1 belongs to this candidate.",
        ),
      ),
    );
    renderAt("/applications/app-1/review");
    await waitForRoute(/application review/i);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      /no application with id app-1 belongs to this candidate/i,
    );
  });

  it("shows a plan with no fields as incomplete rather than ready", async () => {
    server.use(
      ...reviewHandlers({
        detail: applicationDetail({
          plan: plan({
            job_id: "job-1",
            application_id: "app-1",
            resume_id: null,
            fields: [
              field({
                field_id: "f-unknown",
                label: "Security clearance level",
                origin: "NEEDS_USER",
                answer: "",
                required: true,
              }),
            ],
          }),
        }),
      }),
    );
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    const submit = await screen.findByRole("button", {
      name: /submit application/i,
    });
    expect(submit).toBeDisabled();
    const panel = screen.getByRole("region", { name: /application readiness/i });
    expect(within(panel).getByText(/no resume is selected/i)).toBeInTheDocument();
  });
});
