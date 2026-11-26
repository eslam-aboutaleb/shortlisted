import { applicationSummary } from "@/features/applications/msw";
/**
 * The job details screen (spec §40).
 *
 * One posting in full: what it is, what it pays, why it scored as it
 * did, what it asks for, and what can be done about it. The tests are
 * organised around the claims this screen makes rather than around its
 * markup, because each claim has a way of being quietly false:
 *
 *  - an unscored posting shown as "0% fit";
 *  - a posting with no stated salary shown as a number;
 *  - an application complexity invented before any application exists;
 *  - a backend refusal replaced with "something went wrong";
 *  - a dismissal that lived in this browser only, or a write the server
 *    refused reported as though it had been saved.
 *
 * **Handler order matters.** MSW resolves a request against the
 * *first* matching handler in a `server.use(...)` list, so the specific
 * override in each test comes first and the general feature handlers
 * come last.
 */

import { describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";

import type { ApplicationListResponse } from "@/lib/api";
import { server } from "@/test/server";
import { createGate, loadingNodes, renderAt, waitForRoute } from "@/test/render";

import type { Dismissals } from "./msw";
import {
  dismissals,
  dismissalFor,
  jobDetail,
  problem,
  salary,
  unknownSalary,
} from "./msw";

const SETTINGS = {
  version: 4,
  included_roles: ["Backend Engineer"],
  excluded_roles: [],
  role_aliases: {},
  locations: ["Cairo"],
  remote_scope: "country",
  employment_types: ["full_time"],
  seniority_levels: ["SENIOR"],
  min_experience_years: 3,
  salary_floors: { "EGP/MONTH": 40000 },
  require_disclosed_salary: false,
  excluded_companies: { names: [], mode: "substring" },
  preferred_companies: { names: [], mode: "substring" },
  max_age_days: 14,
  complexity_ceiling: "complex",
  technologies: [],
  languages: [],
  industries: [],
  limits: { discover: 50, shortlist: 25, prepare: 10, submit: 5 },
};

const NO_APPLICATION: ApplicationListResponse = {
  items: [],
  next_cursor: null,
  has_more: false,
};

/** One decision write the fake server saw, for the tests that assert on it. */
interface DecisionWrite {
  readonly method: "POST" | "DELETE";
  readonly path: string;
  /** The parsed request body, or `{}` when the request carried none. */
  readonly body: Record<string, unknown>;
}

/**
 * The endpoints this screen reads, and the two decision writes it makes,
 * over the store a test owns.
 *
 * The store is the same shape `notInterestedHandlers` in ./msw keeps,
 * because the decision is server state here too: a test seeds a
 * dismissal before rendering and the page's dismissed state is read
 * from the map the write would have changed, so nothing about the
 * decision can be a flag the page kept to itself.
 */
function detailHandlers(
  options: {
    applications?: ApplicationListResponse;
    dismissed?: Dismissals;
    writes?: DecisionWrite[];
  } = {},
) {
  const jobId = "example-job";
  const dismissed = options.dismissed ?? dismissals();
  const writes = options.writes;
  return [
    http.get(`/api/jobs/${jobId}`, () =>
      HttpResponse.json({
        ...jobDetail(),
        not_interested: dismissalFor(dismissed, jobId),
      }),
    ),
    http.post(`/api/jobs/${jobId}/not-interested`, async ({ request }) => {
      const body = (await request.json().catch(() => ({}))) as Record<string, unknown>;
      writes?.push({
        method: "POST",
        path: `/api/jobs/${jobId}/not-interested`,
        body,
      });
      // A blank reason is no reason at all, mirroring the backend.
      const given = body.reason;
      const reason =
        typeof given === "string" && given.trim() !== "" ? given.trim() : null;
      const stored = { reason, decided_at: "2026-10-15T09:00:00.000Z" };
      dismissed.set(jobId, stored);
      return HttpResponse.json({ job_id: jobId, not_interested: true, ...stored });
    }),
    http.delete(`/api/jobs/${jobId}/not-interested`, () => {
      writes?.push({
        method: "DELETE",
        path: `/api/jobs/${jobId}/not-interested`,
        body: {},
      });
      dismissed.delete(jobId);
      return HttpResponse.json({
        job_id: jobId,
        not_interested: false,
        reason: null,
        decided_at: null,
      });
    }),
    http.get("/api/applications", () =>
      HttpResponse.json(options.applications ?? NO_APPLICATION),
    ),
    http.get("/api/settings", () => HttpResponse.json(SETTINGS)),
  ];
}

async function renderDetails(id = "example-job") {
  renderAt(`/jobs/${id}`);
  await waitForRoute("Job details");
}

describe("job details — states", () => {
  it("shows a loading state with no posting, then the posting when it arrives", async () => {
    const gate = createGate();
    server.use(
      http.get("/api/jobs/example-job", async () => {
        await gate.wait();
        return HttpResponse.json(jobDetail());
      }),
      ...detailHandlers(),
    );
    renderAt("/jobs/example-job");

    await waitFor(() => expect(loadingNodes()).not.toHaveLength(0));
    expect(screen.getByText(/loading job details/i)).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Senior Backend Engineer" })).toBeNull();

    gate.release();

    // The posting's own title is an h2 under the page's h1.
    expect(
      await screen.findByRole("heading", { level: 2, name: "Senior Backend Engineer" }),
    ).toBeInTheDocument();
    expect(loadingNodes()).toHaveLength(0);
  });

  it("says a posting that is not yours is not found, naming the backend's reason", async () => {
    server.use(
      http.get("/api/jobs/missing", () =>
        problem(404, "not_found", "No job with id missing belongs to you.", {
          trace_id: "trace-job-404",
        }),
      ),
      ...detailHandlers(),
    );
    renderAt("/jobs/missing");

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("No job with id missing belongs to you.");
    expect(alert).toHaveTextContent("trace-job-404");
    // Not an empty posting: nothing may render a blank detail page
    // that reads like a posting with no fields.
    expect(screen.queryByRole("region", { name: /^requirements$/i })).toBeNull();
  });
});

describe("job details — the header", () => {
  it("names the posting, the company, the location and the source", async () => {
    server.use(...detailHandlers());
    await renderDetails();

    expect(
      await screen.findByRole("heading", { level: 2, name: "Senior Backend Engineer" }),
    ).toBeInTheDocument();
    const header = screen.getByRole("region", { name: /senior backend engineer/i });
    expect(within(header).getByText("Example Labs")).toBeInTheDocument();
    expect(within(header).getByText("Cairo, Egypt")).toBeInTheDocument();
    expect(within(header).getByText("Greenhouse")).toBeInTheDocument();
    expect(within(header).getByText("Posted")).toBeInTheDocument();
    expect(within(header).getByText("Oct 1, 2026")).toBeInTheDocument();
    expect(within(header).getByText("82% fit")).toBeInTheDocument();
  });

  it("says 'not stated' for a salary the posting never disclosed", async () => {
    server.use(
      http.get("/api/jobs/example-job", () =>
        HttpResponse.json(jobDetail({ salary: unknownSalary(), fit_score: null })),
      ),
      ...detailHandlers(),
    );
    await renderDetails();

    expect(await screen.findByText("Salary not stated")).toBeInTheDocument();
    expect(screen.getByText("Not scored yet")).toBeInTheDocument();
  });

  it("quotes a stated salary as a range in the posting's own currency", async () => {
    server.use(
      http.get("/api/jobs/example-job", () =>
        HttpResponse.json(jobDetail({ salary: salary() })),
      ),
      ...detailHandlers(),
    );
    await renderDetails();

    expect(await screen.findByText("90,000 – 110,000 USD per year")).toBeInTheDocument();
  });

  it("does not invent an application complexity before an application exists", async () => {
    server.use(...detailHandlers());
    await renderDetails();

    // Complexity is produced when a plan is built. With no application,
    // the honest answer is that there is none — not a 0 and not a band
    // guessed from the posting.
    expect(await screen.findByText("Not assessed yet")).toBeInTheDocument();
    expect(screen.getByText(/application complexity/i)).toBeInTheDocument();
  });
});

describe("job details — the analysis sections", () => {
  it("shows every section the spec names, each as its own region", async () => {
    server.use(...detailHandlers());
    await renderDetails();

    for (const name of [
      /why this matches/i,
      /your strengths/i,
      /potential gaps/i,
      /^requirements$/i,
      /preferred requirements/i,
      /technologies/i,
      /full job description/i,
      /application status/i,
    ]) {
      expect(
        await screen.findByRole("region", { name }),
        `missing section ${String(name)}`,
      ).toBeInTheDocument();
    }
  });

  it("shows the stored explanation with the kind it was stored as", async () => {
    server.use(...detailHandlers());
    await renderDetails();

    const why = await screen.findByRole("region", { name: /why this matches/i });
    expect(within(why).getByText(/strong python match/i)).toBeInTheDocument();
    // The kind is a word, not a colour: a screen reader announces it.
    expect(within(why).getAllByText(/^Strength: /).length).toBeGreaterThan(0);
    expect(within(why).getAllByText(/^Gap: /).length).toBeGreaterThan(0);
  });

  it("says when nothing was stored rather than rendering an empty section", async () => {
    server.use(
      http.get("/api/jobs/example-job", () =>
        HttpResponse.json(
          jobDetail({
            strengths: [],
            gaps: [],
            explanations: [],
            requirements: [],
            preferred_requirements: [],
            skills: [],
            description_text: "",
          }),
        ),
      ),
      ...detailHandlers(),
    );
    await renderDetails();

    const why = await screen.findByRole("region", { name: /why this matches/i });
    expect(within(why).getByText(/no fit analysis stored/i)).toBeInTheDocument();
    const description = screen.getByRole("region", { name: /full job description/i });
    expect(
      within(description).getByText(/no description was captured/i),
    ).toBeInTheDocument();
  });

  it("says no application exists yet instead of showing an empty status", async () => {
    server.use(...detailHandlers());
    await renderDetails();

    const status = await screen.findByRole("region", { name: /application status/i });
    expect(
      within(status).getByText(/no application for this posting yet/i),
    ).toBeInTheDocument();
  });
});

describe("job details — an existing application", () => {
  it("reports the application's own status and the complexity its plan carries", async () => {
    server.use(
      http.get("/api/applications/app-1", () =>
        HttpResponse.json({
          application_id: "app-1",
          status: "READY_FOR_REVIEW",
          mode: "REVIEW_AND_SUBMIT",
          plan: {
            job_id: "example-job",
            application_id: "app-1",
            resume_id: "resume-1",
            mode: "REVIEW_AND_SUBMIT",
            complexity: 3,
            warnings: [],
            fields: [],
          },
          checkpoint: null,
          pause: null,
          steps_filled: [],
          fields_filled: [],
          attachments: [],
          screenshots: [],
        }),
      ),
      ...detailHandlers({
        applications: {
          ...NO_APPLICATION,
          items: [
            applicationSummary({
              id: "app-1",
              job_id: "example-job",
              status: "READY_FOR_REVIEW",
              mode: "REVIEW_AND_SUBMIT",
              attempt: 1,
              created_at: "2026-10-03T09:00:00Z",
              updated_at: "2026-10-03T09:05:00Z",
              blocked_reason: null,
            }),
          ],
        },
      }),
    );
    await renderDetails();

    const status = await screen.findByRole("region", { name: /application status/i });
    expect(await within(status).findByText("Ready for review")).toBeInTheDocument();
    // Complexity 3 is a real number from the plan, not an estimate.
    expect(within(status).getByText("3")).toBeInTheDocument();
    expect(within(status).getByRole("link", { name: /resume review/i })).toHaveAttribute(
      "href",
      "/applications/app-1/review",
    );
  });

  it("names a blocked application by the reason the backend recorded", async () => {
    server.use(
      ...detailHandlers({
        applications: {
          ...NO_APPLICATION,
          items: [
            applicationSummary({
              id: "app-2",
              job_id: "example-job",
              status: "BLOCKED",
              mode: "PREPARE_ONLY",
              attempt: 2,
              created_at: "2026-10-03T09:00:00Z",
              updated_at: "2026-10-03T09:30:00Z",
              blocked_reason: "A required question needs your answer.",
            }),
          ],
        },
      }),
    );
    await renderDetails();

    const status = await screen.findByRole("region", { name: /application status/i });
    expect(await within(status).findByText("Needs your input")).toBeInTheDocument();
    expect(
      within(status).getByText("A required question needs your answer."),
    ).toBeInTheDocument();
  });
});

describe("job details — actions", () => {
  it("offers prepare, open, not interested and exclude company", async () => {
    server.use(...detailHandlers());
    await renderDetails();

    expect(
      await screen.findByRole("button", { name: /prepare application/i }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: /open external application/i }),
    ).toHaveAttribute("href", "https://boards.example.test/jobs/example-job/apply");
    // The dismissal lives in its own block below the action row, and it
    // is not a toggle: only the one action that is true now is offered.
    const decision = screen.getByRole("region", {
      name: /not interested in this posting/i,
    });
    expect(
      within(decision).getByRole("button", {
        name: /not interested in senior backend engineer at example labs/i,
      }),
    ).toBeInTheDocument();
    expect(within(decision).queryByRole("button", { name: /restore/i })).toBeNull();
    expect(screen.getByRole("button", { name: /exclude company/i })).toBeInTheDocument();
  });

  it("adds the company to the excluded list through PATCH /api/settings", async () => {
    const patches: Array<Record<string, unknown>> = [];
    server.use(
      http.patch("/api/settings", async ({ request }) => {
        patches.push((await request.json()) as Record<string, unknown>);
        return HttpResponse.json({ ...SETTINGS, version: 5 });
      }),
      ...detailHandlers(),
    );
    const user = userEvent.setup();
    await renderDetails();

    await user.click(await screen.findByRole("button", { name: /exclude company/i }));

    // The dialog names the company and what excluding it does.
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText(/exclude example labs\?/i)).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: /^exclude$/i }));

    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0]).toMatchObject({
      version: 4,
      excluded_companies: { names: ["Example Labs"], mode: "substring" },
    });
    expect(await screen.findByText(/example labs is now excluded/i)).toBeInTheDocument();
  });

  it("surfaces a refusal to exclude rather than claiming the company was excluded", async () => {
    const patches: unknown[] = [];
    server.use(
      http.patch("/api/settings", () => {
        patches.push(1);
        return problem(403, "blocked", "Settings are locked while a search is running.", {
          rule: "settings.locked_during_run",
        });
      }),
      ...detailHandlers(),
    );
    const user = userEvent.setup();
    await renderDetails();

    await user.click(await screen.findByRole("button", { name: /exclude company/i }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: /^exclude$/i }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Settings are locked while a search is running.");
    expect(alert).toHaveTextContent("settings.locked_during_run");
    expect(patches).toHaveLength(1);
    expect(screen.queryByText(/example labs is now excluded/i)).toBeNull();
  });

  it("prepares in PREPARE_ONLY and says so", async () => {
    const modes: string[] = [];
    server.use(
      http.post("/api/applications/prepare", async ({ request }) => {
        const body = (await request.json()) as { mode: string; job_id: string };
        modes.push(body.mode);
        return HttpResponse.json({
          application_id: "app-9",
          status: "PREPARING",
          mode: body.mode,
          opened_browser: false,
          plan: {
            job_id: body.job_id,
            application_id: "app-9",
            resume_id: "resume-1",
            mode: body.mode,
            complexity: 2,
            warnings: [],
            fields: [],
          },
        });
      }),
      ...detailHandlers(),
    );
    const user = userEvent.setup();
    await renderDetails();

    await user.click(await screen.findByRole("button", { name: /prepare application/i }));

    expect(
      await screen.findByText(/prepared an application for this posting/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/nothing is submitted until you approve it/i),
    ).toBeInTheDocument();
    // The notice leads to the review screen, where the approval that
    // submission waits on is actually given.
    expect(screen.getByRole("link", { name: /review it now/i })).toBeInTheDocument();
    expect(modes).toEqual(["PREPARE_ONLY"]);
  });

  it("auto-fills without a dry run by default, and with one when it is asked for", async () => {
    const bodies: Array<{ dry_run?: boolean }> = [];
    server.use(
      http.post("/api/applications/prepare", () =>
        HttpResponse.json({
          application_id: "app-9",
          status: "PREPARING",
          mode: "REVIEW_AND_SUBMIT",
          opened_browser: false,
          plan: null,
        }),
      ),
      // The start endpoint is where the flag travels: a dry run is one run's
      // choice, not a change to what an auto-fill always did.
      http.post("/api/applications/app-9/start", async ({ request }) => {
        bodies.push((await request.json()) as { dry_run?: boolean });
        return HttpResponse.json({
          application_id: "app-9",
          status: "DRY_RUN_COMPLETED",
          mode: "REVIEW_AND_SUBMIT",
          dry_run: true,
          plan: { fields: [], warnings: [], resume_id: null },
          checkpoint: null,
          pause: null,
          steps_filled: [],
          fields_filled: [],
          attachments: [],
          screenshots: [],
        });
      }),
      ...detailHandlers(),
    );
    const user = userEvent.setup();
    await renderDetails();

    const checkbox = screen.getByLabelText(/dry run/i);
    expect(checkbox).not.toBeChecked();
    // The switch explains itself only when it is on, so the default run's
    // screen carries no sentence about a run that was not asked for.
    expect(screen.getByText(/nothing is sent to the employer/i)).not.toBeVisible();

    await user.click(checkbox);
    expect(checkbox).toBeChecked();
    expect(
      await screen.findByText(/nothing is sent to the employer/i),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /auto-fill to review/i }));

    await waitFor(() => expect(bodies).toHaveLength(1));
    expect(bodies[0]).toEqual({ dry_run: true });
    // The result is shown as what it is: a run that stopped on purpose,
    // rather than a form ready for the review that would lead to a submit.
    expect(
      await screen.findByText(/the dry run is ready for your review/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/nothing was submitted/i)).toBeInTheDocument();
    // The run's link is still the review screen - that is where the
    // screenshots a dry run exists to produce are read.
    expect(screen.getByRole("link", { name: /review application/i })).toHaveAttribute(
      "href",
      expect.stringContaining("/applications/app-9/review"),
    );
  });
});

describe("job details — the not-interested decision", () => {
  it("sends the reason the candidate typed with the dismissal", async () => {
    const dismissed = dismissals();
    const writes: DecisionWrite[] = [];
    server.use(...detailHandlers({ dismissed, writes }));
    const user = userEvent.setup();
    await renderDetails();

    await user.type(
      screen.getByLabelText(/why is it not for you/i),
      "The commute is too long",
    );
    await user.click(
      screen.getByRole("button", {
        name: /not interested in senior backend engineer at example labs/i,
      }),
    );

    await waitFor(() => expect(writes).toHaveLength(1));
    expect(writes[0]).toMatchObject({
      method: "POST",
      path: "/api/jobs/example-job/not-interested",
    });
    // The candidate's own words travel verbatim, and the server holds them.
    expect(writes[0]?.body).toEqual({ reason: "The commute is too long" });
    expect(dismissed.get("example-job")).toMatchObject({
      reason: "The commute is too long",
    });

    // The dismissed state comes from the read the write invalidated,
    // not from anything the page kept: the reason it quotes is the one
    // that was sent.
    expect(
      await screen.findByText(/you marked this posting not interested/i),
    ).toBeInTheDocument();
    expect(screen.getByText("Reason: The commute is too long.")).toBeInTheDocument();
    expect(screen.getByText(/decided on oct 15, 2026/i)).toBeInTheDocument();
    // One action at a time: the dismissal control is gone.
    expect(
      screen.queryByRole("button", {
        name: /not interested in senior backend engineer at example labs/i,
      }),
    ).toBeNull();
    expect(screen.queryByLabelText(/why is it not for you/i)).toBeNull();
  });

  it("sends no reason at all when the candidate gives none", async () => {
    const dismissed = dismissals();
    const writes: DecisionWrite[] = [];
    server.use(...detailHandlers({ dismissed, writes }));
    const user = userEvent.setup();
    await renderDetails();

    // Whitespace is the same as silence: neither is a reason.
    await user.type(screen.getByLabelText(/why is it not for you/i), "   ");
    await user.click(
      screen.getByRole("button", {
        name: /not interested in senior backend engineer at example labs/i,
      }),
    );

    await waitFor(() => expect(writes).toHaveLength(1));
    // A blank reason is no reason at all: the field is absent from the
    // write rather than sent as an empty string.
    expect(writes[0]?.body).toEqual({});
    expect(dismissed.get("example-job")).toMatchObject({ reason: null });

    // The decision is still recorded; it simply says no reason was given.
    expect(
      await screen.findByText(/you marked this posting not interested/i),
    ).toBeInTheDocument();
    const decision = screen.getByRole("region", {
      name: /not interested in this posting/i,
    });
    expect(within(decision).queryByText(/^reason:/i)).toBeNull();
    expect(within(decision).getByText(/decided on oct 15, 2026/i)).toBeInTheDocument();
  });

  it("shows a decision the server already holds, and restores the posting on request", async () => {
    const dismissed = dismissals();
    dismissed.set("example-job", {
      reason: "The commuting is not worth the pay",
      decided_at: "2026-10-14T09:00:00.000Z",
    });
    const writes: DecisionWrite[] = [];
    server.use(...detailHandlers({ dismissed, writes }));
    const user = userEvent.setup();
    await renderDetails();

    const decision = screen.getByRole("region", {
      name: /not interested in this posting/i,
    });
    expect(
      within(decision).getByText(/you marked this posting not interested/i),
    ).toBeInTheDocument();
    expect(
      within(decision).getByText("Reason: The commuting is not worth the pay."),
    ).toBeInTheDocument();
    // The date is the server's own, formatted the way the header formats it.
    expect(within(decision).getByText(/decided on oct 14, 2026/i)).toBeInTheDocument();
    // The section states what the decision is and is not.
    expect(
      within(decision).getByText(/the server remembers the decision/i),
    ).toBeInTheDocument();
    expect(
      within(decision).getByText(/the posting itself is unchanged/i),
    ).toBeInTheDocument();
    // The dismissal control is not on offer while a decision stands.
    expect(
      within(decision).queryByRole("button", {
        name: /not interested in senior backend engineer at example labs/i,
      }),
    ).toBeNull();
    expect(within(decision).queryByLabelText(/why is it not for you/i)).toBeNull();

    await user.click(
      within(decision).getByRole("button", {
        name: /restore senior backend engineer at example labs/i,
      }),
    );

    await waitFor(() => expect(writes).toHaveLength(1));
    expect(writes[0]).toMatchObject({
      method: "DELETE",
      path: "/api/jobs/example-job/not-interested",
    });
    expect(dismissed.has("example-job")).toBe(false);

    // The posting reads exactly as it did before the decision: the reason
    // input is back and the decision block is gone.
    expect(await screen.findByLabelText(/why is it not for you/i)).toBeInTheDocument();
    expect(screen.queryByText(/you marked this posting not interested/i)).toBeNull();
  });

  it("says a refused dismissal saved nothing rather than claiming it worked", async () => {
    server.use(
      http.post("/api/jobs/example-job/not-interested", () =>
        problem(500, "internal_error", "The decision could not be saved."),
      ),
      ...detailHandlers(),
    );
    const user = userEvent.setup();
    await renderDetails();

    await user.click(
      screen.getByRole("button", {
        name: /not interested in senior backend engineer at example labs/i,
      }),
    );

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      "That change could not be saved, so the posting is unchanged.",
    );
    // The backend's own wording is carried with the plain sentence.
    expect(alert).toHaveTextContent("The decision could not be saved.");
    // Nothing claims the posting was dismissed, and the control is still there.
    expect(screen.queryByText(/you marked this posting not interested/i)).toBeNull();
    expect(screen.getByLabelText(/why is it not for you/i)).toBeInTheDocument();
  });

  it("says a refused restore left the decision standing", async () => {
    const dismissed = dismissals();
    dismissed.set("example-job", {
      reason: "Too senior for me",
      decided_at: "2026-10-14T09:00:00.000Z",
    });
    server.use(
      http.delete("/api/jobs/example-job/not-interested", () =>
        problem(500, "internal_error", "The decision could not be removed."),
      ),
      ...detailHandlers({ dismissed }),
    );
    const user = userEvent.setup();
    await renderDetails();

    await user.click(
      await screen.findByRole("button", {
        name: /restore senior backend engineer at example labs/i,
      }),
    );

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      "That change could not be saved, so the posting is unchanged.",
    );
    // The decision the server still holds is the one still on screen.
    expect(
      screen.getByText(/you marked this posting not interested/i),
    ).toBeInTheDocument();
    expect(screen.getByText("Reason: Too senior for me.")).toBeInTheDocument();
    expect(dismissed.has("example-job")).toBe(true);
  });
});

it("looks up the job's application independently of the first global list page", async () => {
  const requests: string[] = [];
  server.use(...detailHandlers());
  server.use(
    http.get("/api/applications", ({ request }) => {
      const params = new URL(request.url).searchParams;
      requests.push(params.toString());
      if (params.get("job_id") !== "example-job")
        return HttpResponse.json(
          { detail: "Global list must not be scanned" },
          { status: 500 },
        );
      return HttpResponse.json({
        items: [applicationSummary({ id: "app-page-9", job_id: "example-job" })],
        has_more: false,
        next_cursor: null,
      });
    }),
  );
  await renderDetails();
  await screen.findByRole("region", { name: /application status/i });
  expect(
    requests.some((query) => new URLSearchParams(query).get("job_id") === "example-job"),
  ).toBe(true);
  expect(
    screen.queryByRole("button", { name: "Prepare application" }),
  ).not.toBeInTheDocument();
});
