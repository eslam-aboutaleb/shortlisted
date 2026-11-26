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
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";

import { server } from "@/test/server";

import type { FitDimension } from "@/lib/api";

import {
  answer,
  answersResponse,
  applicationDetail,
  field,
  job,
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

    // Scoped to the Job section: the status label also appears in
    // prose elsewhere on the screen (the retry explanation names the
    // status it would leave alone), and this test is about the badge
    // the job summary carries.
    expect(screen.getByText("Example Inc")).toBeInTheDocument();
    expect(
      within(screen.getByRole("region", { name: /^job$/i })).getByText(
        /ready for review/i,
      ),
    ).toBeInTheDocument();
  });

  /**
   * The rest of the human-review-gate contract (spec §41): what the job
   * pays, where it is, and how well it fits. All three were fetched for
   * this screen and then discarded, which left the one screen a
   * candidate approves on unable to answer the questions a salary, a
   * commute and a match decide.
   */
  it("shows the salary, the location and the fit the decision is made on", async () => {
    // The API reports fit as a whole percentage; the fixture's 0.87 is
    // the weighted score, so the score is pinned here rather than read
    // from a value the label would round to 1%.
    server.use(
      http.get("/api/jobs/:id", () => HttpResponse.json(job({ fit_score: 87 }))),
      ...readyHandlers(),
    );
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    const summary = screen.getByRole("region", { name: /^job$/i });
    // The range the posting stated, rendered through the shared helper:
    // one decimal string per end, exactly as the API sent it.
    expect(
      within(summary).getByText("180,000 – 240,000 EGP per year"),
    ).toBeInTheDocument();
    expect(within(summary).getByText("Cairo, Egypt")).toBeInTheDocument();
    expect(within(summary).getByText("87% fit")).toBeInTheDocument();
    // The analysis, both halves of it: what matched and what did not.
    expect(within(summary).getByRole("list", { name: /strengths/i })).toHaveTextContent(
      "Python/FastAPI experience",
    );
    expect(
      within(summary).getByRole("list", { name: /potential gaps/i }),
    ).toHaveTextContent("Kubernetes");
  });

  it("never renders an absent salary, location or fit score as a zero", async () => {
    // A posting that disclosed nothing: no state's worth of figures, and
    // nothing has scored it. "Not stated" and "Not scored yet" are
    // facts about the posting; "0" would be a claim about the world.
    const bare = job({
      salary: null,
      fit_score: null,
      location: [],
      strengths: [],
      gaps: [],
    });
    server.use(
      http.get("/api/jobs/:id", () => HttpResponse.json(bare)),
      ...readyHandlers(),
    );
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    const summary = screen.getByRole("region", { name: /^job$/i });
    expect(within(summary).getByText("Salary not stated")).toBeInTheDocument();
    expect(within(summary).getByText("Location not stated")).toBeInTheDocument();
    expect(within(summary).getByText("Not scored yet")).toBeInTheDocument();
    expect(within(summary).queryByText(/0% fit/)).toBeNull();
  });

  /**
   * The five-dimension rubric (plan 40), rendered beside the fit score
   * the candidate is deciding on.
   *
   * The fixture is the backend's own vocabulary, one dimension of each
   * evidence tier, so the panel is asserted to carry all three tiers
   * rather than the one that happens to look best. The evidence lines
   * are the career-fact ids the analysis traced to and the verbatim
   * quotes it cited; both travel as the analysis stored them, and
   * neither is derived in the browser.
   */
  const RUBRIC: FitDimension[] = [
    {
      dimension: "cv_match",
      score: 5,
      evidence_tier: "supported",
      evidence: ["fact-python", "3 years of production FastAPI"],
      gaps: [],
    },
    {
      dimension: "target_alignment",
      score: 4,
      evidence_tier: "partial",
      evidence: ["posting asks for distributed systems ownership"],
      gaps: ["the posting names no target seniority to check against"],
    },
    {
      dimension: "compensation",
      score: 3,
      evidence_tier: "unknown",
      evidence: [],
      gaps: ["the posting states no salary band, so nothing was checked"],
    },
    {
      dimension: "cultural_signals",
      score: 4,
      evidence_tier: "partial",
      evidence: ["the team description names code review as a practice"],
      gaps: [],
    },
    {
      dimension: "red_flags",
      score: 5,
      evidence_tier: "supported",
      evidence: ["the posting states it sponsors visas"],
      gaps: [],
    },
  ];

  it("shows the five dimensions beside the fit score, with their tiers and evidence", async () => {
    server.use(
      http.get("/api/jobs/:id", () =>
        HttpResponse.json(job({ fit_score: 87, fit_dimension_scores: RUBRIC })),
      ),
      ...readyHandlers(),
    );
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    const summary = screen.getByRole("region", { name: /^job$/i });
    const dimensions = within(summary).getByRole("list", { name: /fit dimensions/i });
    // Scoped to the dimension rows: a dimension's own evidence and gap
    // lists nest inside it, and counting every listitem underneath
    // would count the evidence rather than the five judgments.
    expect(dimensions.querySelectorAll(":scope > li")).toHaveLength(5);

    // The five dimensions, in the rubric's own vocabulary, with the
    // score and the tier each one stored.
    const cvMatch = within(dimensions).getByText("CV match").closest("li")!;
    expect(within(cvMatch).getByText("5 of 5")).toBeInTheDocument();
    expect(within(cvMatch).getByText("supported")).toBeInTheDocument();
    expect(
      within(cvMatch).getByRole("list", { name: /cv match evidence/i }),
    ).toHaveTextContent("fact-python");
    expect(
      within(cvMatch).getByRole("list", { name: /cv match evidence/i }),
    ).toHaveTextContent("3 years of production FastAPI");

    // Every tier is rendered as its own word: a dimension scored on no
    // evidence is not dressed as one that was.
    for (const label of [
      "Target alignment",
      "Compensation",
      "Cultural signals",
      "Red flags",
    ]) {
      expect(within(dimensions).getByText(label)).toBeInTheDocument();
    }
    expect(within(dimensions).getByText("unknown")).toBeInTheDocument();
    expect(within(dimensions).getAllByText("partial")).toHaveLength(2);

    // What a dimension's evidence is: career-fact ids and verbatim
    // posting quotes, as the analysis reported them.
    const compensation = within(dimensions).getByText("Compensation").closest("li")!;
    expect(
      within(compensation).getByRole("list", { name: /compensation gaps/i }),
    ).toHaveTextContent("the posting states no salary band, so nothing was checked");
  });

  it("names the checks that could move a dimension beside its score", async () => {
    server.use(
      http.get("/api/jobs/:id", () =>
        HttpResponse.json(job({ fit_score: 87, fit_dimension_scores: RUBRIC })),
      ),
      ...readyHandlers(),
    );
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    const summary = screen.getByRole("region", { name: /^job$/i });
    const dimensions = within(summary).getByRole("list", { name: /fit dimensions/i });
    const target = within(dimensions).getByText("Target alignment").closest("li")!;
    // The evidence the judgement traces to...
    expect(
      within(target).getByRole("list", { name: /target alignment evidence/i }),
    ).toHaveTextContent("posting asks for distributed systems ownership");
    // ...and the checks that could move it. A score without the checks
    // is a verdict the candidate cannot question.
    expect(
      within(target).getByRole("list", { name: /target alignment gaps/i }),
    ).toHaveTextContent("the posting names no target seniority to check against");
  });

  it("says the analysis carried no rubric rather than inventing five dimensions", async () => {
    // A v1 analysis stores no rubric, so the projection answers with an
    // empty list. Five invented zeroes would be a verdict nobody made;
    // the screen states the fact instead.
    server.use(
      http.get("/api/jobs/:id", () =>
        HttpResponse.json(job({ fit_score: 87, fit_dimension_scores: [] })),
      ),
      ...readyHandlers(),
    );
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    const summary = screen.getByRole("region", { name: /^job$/i });
    expect(
      within(summary).getByText(/the stored analysis carried no five-dimension rubric/i),
    ).toBeInTheDocument();
    // Not one dimension, not one tier, not one zero invented for it.
    expect(within(summary).queryByRole("list", { name: /fit dimensions/i })).toBeNull();
    expect(within(summary).queryByText(/of 5/)).toBeNull();
    expect(within(summary).queryByText(/supported|partial|unknown/)).toBeNull();
  });

  it("reads a job that predates the field as no rubric, not as a crash", async () => {
    // The field is additive, and a deployment that predates it serves
    // jobs without it. An absent list is the same statement an empty
    // one makes; the screen says so rather than failing to render the
    // most important screen in the product.
    const legacy = job({ fit_score: 87 });
    delete (legacy as Partial<typeof legacy>).fit_dimension_scores;
    server.use(
      http.get("/api/jobs/:id", () => HttpResponse.json(legacy)),
      ...readyHandlers(),
    );
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    const summary = screen.getByRole("region", { name: /^job$/i });
    expect(
      within(summary).getByText(/the stored analysis carried no five-dimension rubric/i),
    ).toBeInTheDocument();
    expect(within(summary).getByText("87% fit")).toBeInTheDocument();
  });

  it("marks a salary the pipeline itself no longer trusts as possibly stale", async () => {
    // A stale figure rendered as fresh is the expensive kind of wrong on
    // the screen where a candidate decides what to accept, so the
    // salary's own lifecycle state is surfaced beside the number.
    const stale = job({
      salary: {
        original: {
          min: { amount: "180000", currency: "EGP" },
          max: { amount: "240000", currency: "EGP" },
          currency: "EGP",
          period: "YEARLY",
          raw_text: "180k–240k EGP per year",
        },
        normalized: { annual: null, monthly: null },
        converted: { egp: null, usd: null },
        bonus: null,
        equity_raw: null,
        state: "SALARY_STALE",
      },
    });
    server.use(
      http.get("/api/jobs/:id", () => HttpResponse.json(stale)),
      ...readyHandlers(),
    );
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    const summary = screen.getByRole("region", { name: /^job$/i });
    expect(within(summary).getByText("Salary may be out of date")).toBeInTheDocument();
    // Still quoted: a stale salary is readable and marked, not hidden.
    expect(
      within(summary).getByText("180,000 – 240,000 EGP per year"),
    ).toBeInTheDocument();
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
    expect(screen.getByRole("alert")).toHaveTextContent(/also needed before submit/i);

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

  it("keeps the submit control inside the sticky action bar", async () => {
    server.use(...readyHandlers());
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    const submit = await screen.findByRole("button", {
      name: /submit application/i,
    });
    const bar = submit.closest('[class*="sticky"]');
    expect(bar).not.toBeNull();
    expect(bar).toHaveClass("static", "lg:sticky", "bottom-0", "z-20");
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
    expect(recorded).toHaveLength(0);
    await user.click(
      await screen.findByRole("button", { name: "Confirm and submit this application" }),
    );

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
    await user.click(
      await screen.findByRole("button", { name: "Confirm and submit this application" }),
    );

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
    await user.click(
      await screen.findByRole("button", { name: "Confirm and submit this application" }),
    );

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

    // Walk the tab order within the review controls and activate whatever takes focus.
    const first = await screen.findByRole("radio", {
      name: /prefer not to answer/i,
    });
    act(() => {
      first.focus();
    });
    for (let index = 0; index < 5; index += 1) {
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
    act(() => {
      first.focus();
    });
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

  it("says a draft was saved, and never claims it was submitted", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(...readyHandlers(recorded));
    const user = userEvent.setup();
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    await user.click(screen.getByRole("button", { name: /save draft/i }));

    // The confirmation is a status, not an alert: a saved draft is a
    // success, and dressing it as a failure would be the wrong
    // announcement for a screen reader to interrupt with.
    const confirmation = await screen.findByText(/draft saved/i);
    expect(confirmation.closest("[role='status']")).not.toBeNull();
    expect(confirmation).toHaveTextContent(/nothing has been submitted/i);
    expect(recorded.some((call) => call.path.endsWith("/submit"))).toBe(false);
    expect(recorded.some((call) => call.path.endsWith("/approve"))).toBe(false);
  });

  it("shows the backend's own reason when a draft cannot be saved", async () => {
    // The write used to be fired with no handler at all, so a refusal
    // arrived as an unhandled rejection on the most important screen in
    // the product and the candidate saw nothing.
    server.use(
      http.put("/api/applications/:id/answers", () =>
        HttpResponse.json(
          {
            type: "about:blank",
            title: "One answer was refused",
            status: 422,
            code: "validation_failed",
            detail: "the answer for f-why is locked by the vendor",
            rule: "answers.locked",
            trace_id: "trace-draft-1",
            errors: [
              { field: "f-why", message: "This answer is locked.", type: "locked" },
            ],
          },
          { status: 422 },
        ),
      ),
      ...readyHandlers(),
    );
    const user = userEvent.setup();
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    await user.click(screen.getByRole("button", { name: /save draft/i }));

    const refusal = (await screen.findByText(/the draft could not be saved/i)).closest(
      "[role='alert']",
    )!;
    expect(refusal).toHaveTextContent(/the answer for f-why is locked by the vendor/i);
    // The rule and the trace id are what make a refusal actionable and
    // findable; dropping either would leave an apology.
    expect(refusal).toHaveTextContent("answers.locked");
    expect(refusal).toHaveTextContent("trace-draft-1");
    // And nothing claims the draft was saved.
    expect(screen.queryByText(/draft saved/i)).toBeNull();
  });

  it("lets a resume chosen by hand satisfy the checklist the plan left empty", async () => {
    // The check used to read `plan.resume_id` while the send path reads
    // `resumeId ?? plan.resume_id`, so selecting a document - or the
    // plan having selected none at all - left the panel insisting no
    // resume was selected above a Submit button waiting on exactly
    // that check.
    server.use(
      ...reviewHandlers({
        detail: applicationDetail({
          plan: reviewPlan({ resume_id: null }),
        }),
        answers: CANDIDATE_ANSWERS,
      }),
    );
    const user = userEvent.setup();
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    const panel = screen.getByRole("region", { name: /application readiness/i });
    expect(within(panel).getByText(/no resume is selected/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /submit application/i })).toBeDisabled();

    await user.click(screen.getByRole("combobox", { name: /resume/i }));
    await user.click(await screen.findByRole("option", { name: /original cv/i }));

    // The selection is what the submit call attaches, so it is the
    // selection the checklist must credit.
    await waitFor(() => {
      const settled = screen.getByRole("region", { name: /application readiness/i });
      expect(within(settled).queryByText(/no resume is selected/i)).toBeNull();
      const resumeCheck = within(settled).getByText("Resume uploaded").closest("li")!;
      expect(within(resumeCheck).getByText("Met")).toBeInTheDocument();
    });
    await confirmEeo(user);
    expect(screen.getByRole("button", { name: /submit application/i })).toBeEnabled();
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

/**
 * The two hand-asked transitions beside Submit.
 *
 * They are here to give a candidate a way out of an application the
 * agent has already run with: skip it, or put it back in the queue.
 * Neither may reach a submitted state, and neither is offered where
 * the lifecycle or the mode would refuse it.
 */
describe("skip and retry on the review screen", () => {
  /** The outcome of the last transition, as it is announced. */
  function outcome() {
    return screen.getByRole("status", { name: /transition result/i });
  }

  it("skips the application and shows the status the server returned", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(...readyHandlers(recorded));
    const user = userEvent.setup();
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    await user.click(
      await screen.findByRole("button", { name: /skip this application/i }),
    );

    // One POST, to the path the API declares, carrying the empty body
    // the optional reason makes legal: a skip needs no justification,
    // so the button must not be made to invent one.
    await waitFor(() => expect(recorded).toHaveLength(1));
    expect(recorded[0]).toMatchObject({
      method: "POST",
      path: "/api/applications/app-1/skip",
      body: {},
    });
    expect(outcome()).toHaveTextContent("Skipped");
    expect(outcome()).toHaveTextContent("The application is now Skipped");
    // Reflected on the screen's own badge, from the same answer.
    expect(
      within(screen.getByRole("region", { name: /^job$/i })).getByText("Skipped"),
    ).toBeInTheDocument();
  });

  it("cannot submit after a skip, and says why", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(...readyHandlers(recorded));
    const user = userEvent.setup();
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    await confirmEeo(user);
    expect(screen.getByRole("button", { name: /submit application/i })).toBeEnabled();

    await user.click(screen.getByRole("button", { name: /skip this application/i }));
    await waitFor(() => expect(outcome()).toHaveTextContent("Skipped"));

    // The candidate is still on a screen where every readiness check
    // passes and the EEO disposition is chosen, and the table has no
    // edge from SKIPPED into SUBMITTING. Offering Submit here would
    // promise a submission the backend cannot make, so the button is
    // shut and the reason is named rather than left to be discovered.
    const submit = screen.getByRole("button", { name: /submit application/i });
    expect(submit).toBeDisabled();
    expect(screen.getByRole("alert")).toHaveTextContent(
      /no step from here into a submission/i,
    );

    await user.click(submit);
    await user.click(submit);
    expect(recorded.some((call) => call.path.endsWith("/submit"))).toBe(false);
    expect(recorded.some((call) => call.path.endsWith("/approve"))).toBe(false);
    // And nothing anywhere on the screen claims it was sent.
    expect(screen.queryByText(/the vendor confirmed/i)).not.toBeInTheDocument();
  });

  it("never carries an approval with a skip", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(...readyHandlers(recorded));
    const user = userEvent.setup();
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    await confirmEeo(user);
    await user.click(screen.getByRole("button", { name: /skip this application/i }));

    await waitFor(() => expect(recorded).toHaveLength(1));
    // The decision the candidate made about submitting is not reused
    // as permission to skip: skip is its own request with its own body.
    expect(recorded[0]!.body).toEqual({});
  });

  it("puts a blocked application back in the queue and shows where it landed", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(
      ...reviewHandlers({
        detail: applicationDetail({ status: "BLOCKED", plan: reviewPlan() }),
        answers: CANDIDATE_ANSWERS,
        recorded,
      }),
    );
    const user = userEvent.setup();
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    await user.click(
      await screen.findByRole("button", { name: /retry this application/i }),
    );

    await waitFor(() => expect(recorded).toHaveLength(1));
    expect(recorded[0]).toMatchObject({
      method: "POST",
      path: "/api/applications/app-1/retry",
      body: {},
    });
    expect(outcome()).toHaveTextContent("Retry recorded");
    // The status is the server's: `RETRY` out of `BLOCKED` lands on
    // `DISCOVERED`, and the screen says `Discovered` because that is
    // what the response said, not what the button implied.
    expect(outcome()).toHaveTextContent("The application is now Discovered");
    expect(outcome()).toHaveTextContent(/the run was kept/i);
    // The screen's own badge moves with that answer. A retry does not
    // re-read the detail - the run it would describe is still held -
    // so a badge that only moved on a refetch would be reporting the
    // status the screen happened to be rendered with.
    expect(
      within(screen.getByRole("region", { name: /^job$/i })).getByText("Discovered"),
    ).toBeInTheDocument();
  });

  it("presents a retry that changes nothing as an answer, never as a failure", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(...readyHandlers(recorded));
    const user = userEvent.setup();
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    // Ready for review is a status a retry produces, so pressing retry
    // here is answered `changed: false` rather than refused. That is a
    // real answer: the same question asked twice.
    await user.click(
      await screen.findByRole("button", { name: /retry this application/i }),
    );

    await waitFor(() => expect(recorded).toHaveLength(1));
    expect(outcome()).toHaveTextContent("Nothing to retry");
    expect(outcome()).toHaveTextContent(/idempotent answer/i);
    expect(outcome()).toHaveTextContent(/nothing was written/i);
    // Not dressed as a refusal: that banner is reserved for a request
    // the backend actually turned down.
    expect(
      screen.queryByText(/the server refused that request/i),
    ).not.toBeInTheDocument();
    expect(within(outcome()).queryByRole("alert")).not.toBeInTheDocument();
  });

  it("offers a retry that can only be a no-op, and says so before it is pressed", async () => {
    server.use(...readyHandlers());
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    expect(
      await screen.findByRole("button", { name: /retry this application/i }),
    ).toBeEnabled();
    const nothingToDo = screen.getByText(/retrying now would change nothing/i);
    expect(nothingToDo).toBeInTheDocument();
    expect(nothingToDo).toHaveTextContent(/already ready for review/i);
  });

  it("hides retry outside Review and submit, and still offers skip", async () => {
    server.use(
      ...reviewHandlers({
        detail: applicationDetail({
          status: "BLOCKED",
          mode: "PREPARE_ONLY",
          plan: reviewPlan(),
        }),
        answers: CANDIDATE_ANSWERS,
      }),
    );
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    // `fail` and `retry` are gated on the mode and answered with a 422
    // that names it, so neither is offered. `skip` carries no mode
    // gate - declining an application is not a submission - but the
    // table has no `SKIP` edge out of `BLOCKED` either, so it is
    // refused for the lifecycle reason instead. Two refusals, each
    // naming its own cause.
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: /submit application/i }),
      ).toBeInTheDocument(),
    );
    expect(
      screen.queryByRole("button", { name: /retry this application/i }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /skip this application/i }),
    ).not.toBeInTheDocument();
    expect(
      within(screen.getByRole("region", { name: /other actions/i })).getByText(
        "Retry this application is not available: this application runs in Prepare only " +
          "mode, and only Review and submit runs may fail or be retried.",
      ),
    ).toBeInTheDocument();
    expect(
      within(screen.getByRole("region", { name: /other actions/i })).getByText(
        "Skip this application is not available from Blocked: the lifecycle has no such " +
          "step from here.",
      ),
    ).toBeInTheDocument();
  });

  it("hides both from a status the lifecycle cannot move, and names the status", async () => {
    server.use(
      ...reviewHandlers({
        detail: applicationDetail({ status: "SUBMITTED", plan: reviewPlan() }),
        answers: CANDIDATE_ANSWERS,
      }),
    );
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: /submit application/i }),
      ).toBeInTheDocument(),
    );
    expect(
      screen.queryByRole("button", { name: /skip this application/i }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /retry this application/i }),
    ).not.toBeInTheDocument();
    const other = within(screen.getByRole("region", { name: /other actions/i }));
    expect(
      other.getByText(
        "Skip this application is not available from Submitted: the lifecycle has no such " +
          "step from here.",
      ),
    ).toBeInTheDocument();
    expect(
      other.getByText(
        "Retry this application is not available from Submitted: the lifecycle has no " +
          "such step from here.",
      ),
    ).toBeInTheDocument();
  });

  it("says exactly what the backend said when it refuses a skip", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(
      ...reviewHandlers({
        detail: applicationDetail({ plan: reviewPlan() }),
        answers: CANDIDATE_ANSWERS,
        recorded,
        transition: {
          skip: {
            refusal: {
              status: 422,
              code: "permanent",
              detail:
                "illegal transition for application: cannot apply skip while in SUBMITTING",
            },
          },
        },
      }),
    );
    const user = userEvent.setup();
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    await user.click(
      await screen.findByRole("button", { name: /skip this application/i }),
    );

    const alert = (await screen.findByText(/the server refused that request/i)).closest(
      "[role='alert']",
    )!;
    expect(alert).toHaveTextContent(
      "illegal transition for application: cannot apply skip while in SUBMITTING",
    );
    // The refusal is the backend's sentence, not an apology.
    expect(alert).not.toHaveTextContent(/something went wrong/i);
    // And a refusal is not a status change: nothing moved.
    expect(
      screen.queryByRole("status", { name: /transition result/i }),
    ).not.toBeInTheDocument();
    expect(
      within(screen.getByRole("region", { name: /^job$/i })).getByText(
        "Ready for review",
      ),
    ).toBeInTheDocument();
    expect(recorded).toHaveLength(1);
  });

  it("keeps Submit shut in a mode the server refuses to submit in", async () => {
    // `SUBMITTING_MODES` on the backend is exactly `{REVIEW_AND_SUBMIT}`.
    // This screen once also accepted `AUTO_SUBMIT`, which is not an
    // OperationMode at all, so it offered a Submit button the server answers
    // with a 422. The gate must name the server's set, not a superset of it.
    //
    // Readiness and the EEO disposition are BOTH satisfied in every case
    // below, otherwise the button would be shut for an unrelated reason and
    // the assertion would pass whatever the mode gate did.
    for (const mode of ["FILL_ONLY", "PREPARE_ONLY", "SEARCH_ONLY", "AUTO_SUBMIT"]) {
      server.use(
        ...reviewHandlers({
          detail: applicationDetail({
            mode,
            status: "READY_FOR_REVIEW",
            plan: reviewPlan(),
          }),
          answers: CANDIDATE_ANSWERS,
        }),
      );
      const user = userEvent.setup();
      const { unmount } = renderAt("/applications/app-1/review");
      await waitForRoute(/Senior Backend Engineer/i);
      await confirmEeo(user);

      const submit = screen.getByRole("button", { name: /submit application/i });
      expect(submit, mode).toBeDisabled();
      unmount();
    }

    // And the control case: the one mode the server allows, with the same
    // readiness and the same disposition, is enabled. Without this the loop
    // above would pass on a screen where Submit is never enabled at all.
    server.use(
      ...reviewHandlers({
        detail: applicationDetail({
          mode: "REVIEW_AND_SUBMIT",
          status: "READY_FOR_REVIEW",
          plan: reviewPlan(),
        }),
        answers: CANDIDATE_ANSWERS,
      }),
    );
    const user = userEvent.setup();
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);
    await confirmEeo(user);
    expect(screen.getByRole("button", { name: /submit application/i })).toBeEnabled();
  });

  it("keeps Skip and Retry reachable from the keyboard", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(...readyHandlers(recorded));
    const user = userEvent.setup();
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    const skip = await screen.findByRole("button", { name: /skip this application/i });
    skip.focus();
    expect(skip).toHaveFocus();
    await user.keyboard("{Enter}");

    await waitFor(() => expect(recorded).toHaveLength(1));
    expect(recorded[0]).toMatchObject({
      path: "/api/applications/app-1/skip",
    });
  });
});

/**
 * The questions the agent could not answer from the candidate's
 * documents, and the fields still missing.
 *
 * The agent writes for those questions anyway - as a draft the
 * candidate confirms, corrects or replaces - because a blank is a
 * worse review than a paragraph to fix. What a draft never does
 * is settle anything: it is not an answer, it clears no readiness
 * rule, and the row it sits in is red until a person stands
 * behind it.
 */
describe("drafts and missing fields on the review screen", () => {
  const DRAFT_TEXT =
    "This posting emphasises its billing work; [add the project where you did this].";
  const DRAFT_NOTE =
    "the agent drafted this because your documents could not answer it; confirm, correct or replace it before submitting";

  /**
   * The default plan with its one generated answer demoted to a
   * draft: nothing in the CV could ground "why this role", so the
   * agent wrote for it and flagged what it wrote.
   */
  function draftedPlan() {
    return plan({
      job_id: "job-1",
      application_id: "app-1",
      resume_id: "resume-1",
      warnings: ["Desired salary requires your decision."],
      fields: [
        field({
          field_id: "f-role",
          label: "Current title",
          answer: "Backend Engineer",
          origin: "CV_FACT",
          confidence: 0.97,
          evidence_ids: ["fact-python"],
        }),
        field({
          field_id: "f-why",
          label: "Why do you want to work at Acme?",
          required: true,
          draft: DRAFT_TEXT,
          note: DRAFT_NOTE,
        }),
        field({
          field_id: "f-salary",
          label: "Desired salary",
          category: "salary",
          required: true,
        }),
        field({
          field_id: "f-auth",
          label: "Are you authorized to work in this country?",
          kind: "CHECKBOX",
          category: "work_authorization",
          required: true,
        }),
      ],
    });
  }

  /** The row of the question the agent drafted for. */
  function draftedRow() {
    return screen.getByText("Why do you want to work at Acme?").closest("tr")!;
  }

  it("shows the draft the agent wrote, named as a draft", async () => {
    server.use(...reviewHandlers({ detail: applicationDetail({ plan: draftedPlan() }) }));
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    const table = await screen.findByRole("table");
    const row = within(table).getByRole("row", {
      name: /why do you want to work at acme/i,
    });
    const scoped = within(row);
    expect(scoped.getByText(DRAFT_TEXT)).toBeInTheDocument();
    expect(
      scoped.getByText(/draft from the agent — not your answer/i),
    ).toBeInTheDocument();
    // The note says why it is there, in the backend's own words.
    expect(scoped.getByText(DRAFT_NOTE)).toBeInTheDocument();
    // The row does not claim an answer exists: the badge, the source
    // line and the count all say unanswered.
    expect(scoped.getByText("No answer yet")).toBeInTheDocument();
    expect(
      scoped.getByText(
        /no answer yet — the agent drafted text below for you to confirm/i,
      ),
    ).toBeInTheDocument();
    expect(scoped.queryByText(/^generated$/i)).toBeNull();
  });

  it("marks the fields that keep Submit shut in red, and names the reason", async () => {
    server.use(...reviewHandlers({ detail: applicationDetail({ plan: draftedPlan() }) }));
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    const draft = draftedRow();
    expect(draft).toHaveClass("bg-status-danger-surface");
    expect(draft.querySelector("td")).toHaveClass("border-status-danger");
    expect(
      within(draft).getByText(/required and unanswered — the draft below/i),
    ).toBeInTheDocument();

    // A plain gap is red for the same reason, and an answered field
    // is not: the highlight tracks the rule, not the row.
    const table = await screen.findByRole("table");
    const salary = within(table).getByText("Desired salary").closest("tr")!;
    expect(salary).toHaveClass("bg-status-danger-surface");
    expect(within(salary).getByText("Required and unanswered")).toBeInTheDocument();
    const title = within(table).getByText("Current title").closest("tr")!;
    expect(title).not.toHaveClass("bg-status-danger-surface");
  });

  it("holds a draft to the readiness rules it clears nothing of", async () => {
    server.use(...reviewHandlers({ detail: applicationDetail({ plan: draftedPlan() }) }));
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    const panel = await screen.findByRole("region", { name: /application readiness/i });
    // All three required fields still count as unanswered, the drafted
    // one included.
    expect(
      within(panel).getByText(
        /3 required field\(s\) have no answer: Why do you want to work at Acme\?/,
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /submit application/i })).toBeDisabled();
  });

  it("starts an edited answer from the draft, and saving makes it the candidate's", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(
      ...reviewHandlers({
        detail: applicationDetail({ plan: draftedPlan() }),
        recorded,
      }),
    );
    const user = userEvent.setup();
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    await user.click(
      within(draftedRow()).getByRole("button", {
        name: /edit why do you want to work at acme\?/i,
      }),
    );

    const editor = screen.getByRole("region", { name: /edit why do you want/i });
    // Confirming a draft the candidate agrees with is one save: the
    // box opens with the agent's text rather than empty.
    expect(within(editor).getByRole("textbox", { name: /your answer/i })).toHaveValue(
      DRAFT_TEXT,
    );
    expect(
      within(editor).getByText(/saving makes this answer yours/i),
    ).toBeInTheDocument();

    await user.click(within(editor).getByRole("button", { name: /save answer/i }));

    await waitFor(() => expect(recorded).toHaveLength(1));
    expect(recorded[0]).toMatchObject({
      method: "PUT",
      path: "/api/applications/app-1/answers",
      body: {
        answers: {
          "f-role": "Backend Engineer",
          "f-why": DRAFT_TEXT,
        },
      },
    });
  });

  it("stops showing a draft the moment the candidate has answered", async () => {
    server.use(
      ...reviewHandlers({
        detail: applicationDetail({ plan: draftedPlan() }),
        answers: answersResponse("app-1", [
          answer({
            id: "a-why",
            field_id: "f-why",
            question_text: "Why do you want to work at Acme?",
            value: "I want the billing work.",
            origin: "USER_PROVIDED",
            edited_by_user: true,
          }),
        ]),
      }),
    );
    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    const table = await screen.findByRole("table");
    const row = within(table)
      .getByText("Why do you want to work at Acme?")
      .closest("tr")!;
    expect(within(row).getByText("I want the billing work.")).toBeInTheDocument();
    expect(within(row).queryByText(DRAFT_TEXT)).toBeNull();
    expect(within(row).queryByText(/draft from the agent/i)).toBeNull();
    // The row is still red - the salary and the check remain - but
    // not for this question any more.
    expect(row).not.toHaveClass("bg-status-danger-surface");
    expect(within(row).getByText(/^typed by you$/i)).toBeInTheDocument();
  });
});
