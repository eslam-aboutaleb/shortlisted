/**
 * The dashboard (spec §39, §55).
 *
 * The landing page, so it carries the most dangerous kind of number:
 * five counts, each of which could mean something subtly wrong. The
 * tests are written so that each one fails if its number starts
 * meaning the wrong thing.
 *
 * **Handler order matters.** MSW resolves a request against the
 * *first* matching handler in a `server.use(...)` list, so the specific
 * override in each test comes first and the general feature handlers
 * come last.
 *
 * The loading test is gated: it parks the response, asserts the
 * loading state is on screen *and* that no count has been rendered,
 * releases, and only then asserts the counts. A page that rendered no
 * loading state would fail it; a test that only waited for the data
 * would pass against such a page and prove nothing about it.
 *
 * The funnel test is the one about an absent value. The funnel
 * cannot measure the `filtered` stage — nothing persists a
 * filtered-out posting — so it arrives with `count: null` and
 * `supported: false`. Rendering a 0 there would claim a measurement
 * nobody took.
 *
 * The search-activity tests are the first to exercise
 * `SearchActivity`, which reads an endpoint nothing handled until the
 * fixture landed: in vitest the request was unhandled and escaped
 * past MSW into `DiscoveryActivityError`, and in MSW-mode e2e it
 * reached the real backend, so the dashboard baselines used to encode
 * whichever database regenerated them. None of the three could have
 * passed against that hole, which is what makes them evidence the
 * handler exists.
 */

import { beforeEach, describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";

import { server } from "@/test/server";
import { PROFILE, SETTINGS } from "@/test/handlers";
import { createGate, loadingNodes, renderAt, waitForRoute } from "@/test/render";
import { discoveryRun } from "@/test/handlers";

import { greetingFor } from "./greeting";
import {
  dashboardHandlers,
  discoveryRuns,
  fitScan,
  funnelAnalytics,
  problem,
} from "./msw";

/**
 * The stop state every dashboard test starts from: running.
 *
 * Registered in a `beforeEach` rather than at module scope because
 * `@/test/render` resets the handlers after each test: a module-level
 * handler would answer the first render and nothing after it, leaving
 * the banner reading its state from the network.
 */
beforeEach(() => {
  server.use(
    http.get("/api/settings/system", () =>
      HttpResponse.json({
        stopped: false,
        trigger: null,
        stop_file: "/opt/job-agent/STOP",
        stop_state_file: "var/system/stop.json",
      }),
    ),
  );
});

/** The summary a dashboard test starts from, with one recommendation. */
const SUMMARY = {
  new_matches: 7,
  shortlisted: 3,
  ready_to_apply: 1,
  applied: 4,
  needs_your_input: 1,
  card_statuses: {
    new_matches: ["DISCOVERED", "NORMALIZED", "ENRICHED", "SCORED"],
    shortlisted: ["SHORTLISTED"],
    ready_to_apply: ["READY_FOR_REVIEW"],
    applied: ["SUBMITTED"],
    needs_your_input: ["BLOCKED", "SUBMISSION_UNCERTAIN"],
  },
  recommendations: [
    {
      job_id: "example-job",
      title: "Senior Backend Engineer",
      company: "Example Labs",
      company_normalized: "example labs",
      location: "Cairo, Egypt",
      remote_type: "REMOTE",
      source: "greenhouse",
      url: "https://example.com/jobs/1",
      score: 82,
      weighted_score: 0.86,
      strengths: ["Python", "PostgreSQL"],
      gaps: ["Kubernetes"],
    },
  ],
};

const FUNNEL = funnelAnalytics({
  stages: [
    {
      stage: "discovered",
      entity: "jobs",
      statuses: ["DISCOVERED"],
      count: 12,
      supported: true,
    },
    {
      stage: "normalized",
      entity: "jobs",
      statuses: ["NORMALIZED"],
      count: 9,
      supported: true,
    },
    {
      stage: "filtered",
      entity: "jobs",
      statuses: ["REJECTED"],
      count: null,
      supported: false,
      note: "no row holds a filtered-out posting, so this is unmeasured, not zero.",
    },
    { stage: "scored", entity: "jobs", statuses: ["SCORED"], count: 7, supported: true },
    {
      stage: "shortlisted",
      entity: "jobs",
      statuses: ["SHORTLISTED"],
      count: 3,
      supported: true,
    },
    {
      stage: "ready",
      entity: "applications",
      statuses: ["READY_FOR_REVIEW"],
      count: 1,
      supported: true,
    },
    {
      stage: "applied",
      entity: "applications",
      statuses: ["SUBMITTED"],
      count: 4,
      supported: true,
    },
  ],
});

/**
 * Four runs: one short of the cap, so the section hides nothing.
 *
 * The boundary case is what stops the truncation line from becoming
 * furniture — a page with two searches must not tell its reader that
 * older runs are not listed.
 */
const FOUR_RUNS = discoveryRuns(
  Array.from({ length: 4 }, (_, index) =>
    discoveryRun({ run_id: `run-${index + 1}`, run_key: `run-key-${index + 1}` }),
  ),
);

describe("the greeting", () => {
  it("follows the time of day", () => {
    expect(greetingFor(9)).toBe("Good morning");
    expect(greetingFor(12)).toBe("Good afternoon");
    expect(greetingFor(18)).toBe("Good evening");
    // The first five hours belong to the night just ending: "Good
    // morning" at 02:00 is not a greeting, it is a mistake.
    expect(greetingFor(0)).toBe("Good evening");
    expect(greetingFor(23)).toBe("Good evening");
  });

  it("covers every hour of the day without a gap", () => {
    const seen = new Set(Array.from({ length: 24 }, (_, hour) => greetingFor(hour)));
    expect([...seen].sort()).toEqual(["Good afternoon", "Good evening", "Good morning"]);
  });

  it("appears on the dashboard", async () => {
    server.use(...dashboardHandlers({ summary: SUMMARY }));
    renderAt("/");
    await waitForRoute("Dashboard");
    expect(
      await screen.findByText(/Good (morning|afternoon|evening)/),
    ).toBeInTheDocument();
  });
});

describe("dashboard — the five cards", () => {
  it("shows a loading state with no counts, then the counts when they arrive", async () => {
    const gate = createGate();
    server.use(
      http.get("/api/dashboard/summary", async () => {
        await gate.wait();
        return HttpResponse.json(SUMMARY);
      }),
      ...dashboardHandlers(),
    );
    renderAt("/");

    await waitFor(() => expect(loadingNodes()).not.toHaveLength(0));
    expect(screen.getByText(/loading dashboard/i)).toBeInTheDocument();
    // The numbers are the whole point of the page; none of them may be
    // on screen while the request is in flight.
    expect(screen.queryByText("New matches")).toBeNull();
    expect(screen.queryByText("Needs your input")).toBeNull();

    gate.release();

    expect(await screen.findByText("New matches")).toBeInTheDocument();
    // The funnel reads separately, so its loading state is still up:
    // waiting for "no loading at all" rather than for the cards is what
    // makes this assertion mean something.
    await waitFor(() => expect(loadingNodes()).toHaveLength(0));
  });

  it("shows all five cards with their numbers", async () => {
    server.use(...dashboardHandlers({ summary: SUMMARY }));
    renderAt("/");
    await waitForRoute("Dashboard");

    const expected: Array<[string, string]> = [
      ["New matches", "7"],
      ["Shortlisted", "3"],
      ["Ready to apply", "1"],
      ["Applied", "4"],
      ["Needs your input", "1"],
    ];
    for (const [label, value] of expected) {
      const card = await screen.findByRole("group", { name: label });
      expect(within(card).getByText(value)).toBeInTheDocument();
    }
  });

  it("says which statuses each number counts, so a card can be read without the code", async () => {
    server.use(...dashboardHandlers({ summary: SUMMARY }));
    renderAt("/");
    await waitForRoute("Dashboard");

    const needsYou = await screen.findByRole("group", { name: "Needs your input" });
    // "Needs your input" means *a person is waiting*, not *the run
    // failed*. The statuses are published so the number is not a
    // mystery.
    expect(
      within(needsYou).getByText(/blocked, submission uncertain/i),
    ).toBeInTheDocument();
  });

  it("says 'not stated' rather than implying a card counts nothing", async () => {
    server.use(...dashboardHandlers({ summary: { ...SUMMARY, card_statuses: {} } }));
    renderAt("/");
    await waitForRoute("Dashboard");

    const card = await screen.findByRole("group", { name: "New matches" });
    expect(within(card).getByText(/counts not stated/i)).toBeInTheDocument();
  });

  it("renders a measured zero as a zero", async () => {
    server.use(
      ...dashboardHandlers({
        summary: { ...SUMMARY, new_matches: 0, recommendations: [] },
      }),
    );
    renderAt("/");
    await waitForRoute("Dashboard");

    const card = await screen.findByRole("group", { name: "New matches" });
    expect(within(card).getByText("0")).toBeInTheDocument();
  });
});

describe("dashboard — recommended jobs", () => {
  it("shows the recommendations the backend ranked, with their scores", async () => {
    server.use(...dashboardHandlers({ summary: SUMMARY }));
    renderAt("/");
    await waitForRoute("Dashboard");

    const section = await screen.findByRole("region", { name: /recommended jobs/i });
    expect(
      within(section).getByRole("heading", { name: "Senior Backend Engineer" }),
    ).toBeInTheDocument();
    expect(within(section).getByText("Example Labs")).toBeInTheDocument();
    expect(within(section).getByText("82% fit")).toBeInTheDocument();
    expect(within(section).getByText("✓ Strength: Python")).toBeInTheDocument();
    expect(within(section).getByText("⚠ Gap: Kubernetes")).toBeInTheDocument();
  });

  it("links each recommendation at its own posting", async () => {
    server.use(...dashboardHandlers({ summary: SUMMARY }));
    renderAt("/");
    await waitForRoute("Dashboard");

    const section = await screen.findByRole("region", { name: /recommended jobs/i });
    expect(
      within(section).getByRole("link", { name: "View example-job" }),
    ).toHaveAttribute("href", "/jobs/example-job");
  });

  it("says there is nothing to recommend rather than rendering an empty list", async () => {
    server.use(...dashboardHandlers({ summary: { ...SUMMARY, recommendations: [] } }));
    renderAt("/");
    await waitForRoute("Dashboard");

    const section = await screen.findByRole("region", { name: /recommended jobs/i });
    expect(within(section).getByText(/no recommendations yet/i)).toBeInTheDocument();
  });

  it("names both ways to ask for a scan when nothing has been judged", async () => {
    server.use(...dashboardHandlers({ summary: { ...SUMMARY, recommendations: [] } }));
    renderAt("/");
    await waitForRoute("Dashboard");

    const section = await screen.findByRole("region", { name: /recommended jobs/i });
    // The empty state is a dead end unless it says how to fill it: the button
    // and the host agent's command are the two ways, and both are named.
    expect(within(section).getByText(/press start scan/i)).toBeInTheDocument();
    expect(within(section).getByText(/\/recommend/)).toBeInTheDocument();
    expect(within(section).getByRole("button", { name: "Start scan" })).toBeEnabled();
  });

  it("asks the server for a scan and then says it is waiting", async () => {
    const posts: string[] = [];
    // The press has to change what the page reads back, so the summary is
    // served from a state the POST moves: a static fixture would answer
    // "never asked" and prove only that the button sent a request.
    let scan: ReturnType<typeof fitScan> | null = null;
    server.use(
      http.post("/api/fit-scans", () => {
        posts.push("posted");
        scan = fitScan();
        return HttpResponse.json(scan);
      }),
      http.get("/api/dashboard/summary", () =>
        HttpResponse.json({ ...SUMMARY, recommendations: [], fit_scan: scan }),
      ),
      ...dashboardHandlers({ summary: { ...SUMMARY, recommendations: [] } }),
    );
    renderAt("/");
    await waitForRoute("Dashboard");

    const section = await screen.findByRole("region", { name: /recommended jobs/i });
    await userEvent.click(within(section).getByRole("button", { name: "Start scan" }));

    // The press is a request, not a score: nothing is judged here, and the
    // section says so rather than looking as if the click did nothing.
    await waitFor(() => expect(posts).toHaveLength(1));
    await waitFor(() =>
      expect(
        within(section).getByRole("button", { name: "Waiting for the host agent" }),
      ).toBeDisabled(),
    );
    expect(
      within(section).getByText(/a scan is waiting for the host agent/i),
    ).toBeInTheDocument();
  });

  it("says a waiting scan is waiting rather than that there is nothing to recommend", async () => {
    server.use(
      ...dashboardHandlers({
        summary: {
          ...SUMMARY,
          recommendations: [],
          fit_scan: fitScan({ status: "REQUESTED" }),
        },
      }),
    );
    renderAt("/");
    await waitForRoute("Dashboard");

    const section = await screen.findByRole("region", { name: /recommended jobs/i });
    expect(
      within(section).getByText(/a scan is waiting for the host agent/i),
    ).toBeInTheDocument();
    expect(
      within(section).queryByText(/no recommendations yet/i),
    ).not.toBeInTheDocument();
  });

  it("reports what an answered scan actually judged, and that it recommended none", async () => {
    server.use(
      ...dashboardHandlers({
        summary: {
          ...SUMMARY,
          recommendations: [],
          fit_scan: fitScan({
            status: "ANSWERED",
            jobs_requested: 20,
            jobs_reviewed: 20,
            answered_at: "2026-02-01T09:10:00Z",
          }),
        },
      }),
    );
    renderAt("/");
    await waitForRoute("Dashboard");

    const section = await screen.findByRole("region", { name: /recommended jobs/i });
    expect(
      within(section).getByText(/judged 20 of the 20 postings/i),
    ).toBeInTheDocument();
  });

  it("labels a host verdict as the agent's own judgement, not a fit score", async () => {
    server.use(
      ...dashboardHandlers({
        summary: {
          ...SUMMARY,
          recommended_by: "host_agent",
          recommendations: [
            { ...SUMMARY.recommendations[0]!, evaluated_by: "host_agent", score: 78 },
          ],
        },
      }),
    );
    renderAt("/");
    await waitForRoute("Dashboard");

    const section = await screen.findByRole("region", { name: /recommended jobs/i });
    // No model ran, so "78% fit" would be a claim nobody made.
    expect(within(section).getByText("78/100, host-judged")).toBeInTheDocument();
    expect(within(section).queryByText("78% fit")).not.toBeInTheDocument();
    expect(within(section).getByText(/judged the best fit/i)).toBeInTheDocument();
  });
});

describe("dashboard — the funnel", () => {
  it("shows a measured zero as zero and an unmeasurable stage as unmeasurable", async () => {
    server.use(
      ...dashboardHandlers({
        funnel: {
          ...FUNNEL,
          stages: [
            ...FUNNEL.stages,
            {
              stage: "withdrawn",
              entity: "jobs",
              statuses: ["WITHDRAWN"],
              count: 0,
              supported: true,
            },
          ],
        },
      }),
    );
    renderAt("/");
    await waitForRoute("Dashboard");

    const funnel = await screen.findByRole("region", { name: /pipeline funnel/i });

    // A stage that measured nothing says 0.
    const withdrawn = within(funnel).getByRole("row", { name: /withdrawn/i });
    expect(within(withdrawn).getByText("0")).toBeInTheDocument();

    // A stage that could not be measured must never say 0.
    const filtered = within(funnel).getByRole("row", { name: /filtered/i });
    expect(within(filtered).getByText("Not measurable")).toBeInTheDocument();
    expect(within(filtered).queryByText("0")).toBeNull();
    // The backend's reason is carried through verbatim.
    expect(within(filtered).getByText(/unmeasured, not zero/i)).toBeInTheDocument();
  });

  it("names the statuses each funnel stage counts", async () => {
    server.use(...dashboardHandlers({ summary: SUMMARY }));
    renderAt("/");
    await waitForRoute("Dashboard");

    const funnel = await screen.findByRole("region", { name: /pipeline funnel/i });
    const applied = within(funnel).getByRole("row", { name: /applied/i });
    expect(within(applied).getByText("SUBMITTED")).toBeInTheDocument();
  });

  it("does not lose the whole page when the funnel cannot be read", async () => {
    server.use(
      http.get("/api/analytics/funnel", () =>
        problem(500, "internal_error", "The funnel could not be counted.", {
          trace_id: "trace-funnel-500",
        }),
      ),
      ...dashboardHandlers(),
    );
    renderAt("/");
    await waitForRoute("Dashboard");

    // The summary still renders; only the funnel section reports the
    // failure.
    expect(await screen.findByText("New matches")).toBeInTheDocument();
    const funnel = screen.getByRole("region", { name: /pipeline funnel/i });
    expect(
      within(funnel).getByText("The funnel could not be counted."),
    ).toBeInTheDocument();
    expect(within(funnel).getByText("trace-funnel-500")).toBeInTheDocument();
  });
});

describe("dashboard — search activity", () => {
  it("lists the six most recent runs and states how many it did not list", async () => {
    // The default fixture: the same eight runs the visual baselines
    // are captured with, so what this pins is what the baseline
    // shows.
    server.use(...dashboardHandlers({ summary: SUMMARY }));
    renderAt("/");
    await waitForRoute("Dashboard");

    const activity = await screen.findByRole("region", { name: /search activity/i });
    // No read failure: a request that 404'd or escaped the worker
    // would render the section's error branch instead of any card.
    expect(screen.queryByText("Search activity could not be loaded")).toBeNull();

    // Six cards — the cap — and six real runs inside them, so the
    // count is also the proof the handler answered.
    const cards = within(activity).getAllByRole("listitem");
    expect(cards).toHaveLength(6);
    expect(within(activity).getAllByText("Search complete")).toHaveLength(6);

    // The six kept are the newest six. The fixture scores a different
    // number on every run, so the two that are hidden are named by
    // what they scored and asserted absent — a cap that dropped the
    // oldest instead would render those and drop these.
    // Each card states the whole funnel, so the scored count is read
    // inside the sentence that carries the rest of it.
    expect(within(activity).getByText(/^12 found · .*· 5 scored$/)).toBeInTheDocument();
    expect(within(activity).queryByText(/· 17 scored$/)).toBeNull();
    expect(within(activity).queryByText(/· 19 scored$/)).toBeNull();

    // What the cap hid, in both numbers a reader can check: what is
    // shown, and how many runs exist. A list that simply stopped
    // would read as "these are all of them".
    const truncation = await within(activity).findByText(
      /Showing the 6 most recent of 8 runs\. Older runs are not listed on this page\./,
    );
    // A fact about the list, not a failure: published politely, and
    // never announced as an alert.
    expect(truncation).toHaveAttribute("role", "status");
    expect(truncation.closest('[role="alert"]')).toBeNull();
  });

  it("says nothing about truncation when every run is listed", async () => {
    // Four runs, one short of the cap.
    server.use(...dashboardHandlers({ summary: SUMMARY, runs: FOUR_RUNS }));
    renderAt("/");
    await waitForRoute("Dashboard");

    const activity = await screen.findByRole("region", { name: /search activity/i });
    expect(within(activity).getAllByRole("listitem")).toHaveLength(4);
    // The absence at the boundary is the assertion: the line belongs
    // to a list that hid something, and nowhere else.
    expect(within(activity).queryByText(/Showing the/)).toBeNull();
    expect(within(activity).queryByText(/not listed on this page/)).toBeNull();
  });

  it("explains what a run searched for, who answered, and why it kept nothing", async () => {
    // A run that recorded everything the row holds: the terms, two
    // sources where one failed, and a funnel that kept nothing because
    // the candidate's own rules emptied it.
    server.use(
      ...dashboardHandlers({
        summary: SUMMARY,
        runs: [
          discoveryRun({
            run_id: "run-explained",
            run_key: "run-key-explained",
            jobs_discovered: 40,
            jobs_deduplicated: 6,
            jobs_filtered_out: 34,
            jobs_shortlisted: 0,
            jobs_scored: 0,
            search_plan: {
              roles: ["Python Engineer", "Backend Engineer"],
              technologies: ["PostgreSQL"],
              locations: ["Cairo"],
            },
            sources: [
              { name: "greenhouse", status: "ok", fetched_count: 31 },
              { name: "lever", status: "failed", fetched_count: 0 },
            ],
          }),
        ],
      }),
    );
    renderAt("/");
    await waitForRoute("Dashboard");

    const activity = await screen.findByRole("region", { name: /search activity/i });
    expect(
      within(activity).getByText(
        "Roles: Python Engineer, Backend Engineer · Technologies: PostgreSQL · Locations: Cairo",
      ),
    ).toBeInTheDocument();
    expect(
      within(activity).getByText("Sources: 1 answered · 1 failed (lever)"),
    ).toBeInTheDocument();
    expect(
      within(activity).getByText(
        "40 found · 6 duplicates · 34 filtered out by your rules · 0 kept for scoring · 0 scored",
      ),
    ).toBeInTheDocument();
    // The reason is stated only because the run kept nothing, and it
    // names the stage that emptied it rather than blaming the sources.
    expect(
      within(activity).getByText(
        "Every posting found was filtered out by your saved rules (roles, location, salary, freshness).",
      ),
    ).toBeInTheDocument();
  });

  it("says a run kept postings but nothing scored when no model is configured", async () => {
    server.use(
      ...dashboardHandlers({
        summary: SUMMARY,
        runs: [
          discoveryRun({
            run_id: "run-unscored",
            run_key: "run-key-unscored",
            jobs_shortlisted: 7,
            jobs_scored: 0,
          }),
        ],
      }),
    );
    renderAt("/");
    await waitForRoute("Dashboard");

    const activity = await screen.findByRole("region", { name: /search activity/i });
    expect(
      within(activity).getByText("7 kept, none scored: fit scoring needs a model key."),
    ).toBeInTheDocument();
  });

  it("says a run recorded no search terms instead of implying it searched for nothing", async () => {
    server.use(
      ...dashboardHandlers({
        summary: SUMMARY,
        runs: [
          discoveryRun({
            run_id: "run-legacy",
            run_key: "run-key-legacy",
            search_plan: {},
            sources: [],
          }),
        ],
      }),
    );
    renderAt("/");
    await waitForRoute("Dashboard");

    const activity = await screen.findByRole("region", { name: /search activity/i });
    expect(
      within(activity).getByText("What this run searched for was not recorded."),
    ).toBeInTheDocument();
    expect(
      within(activity).getByText("No source results were recorded for this run."),
    ).toBeInTheDocument();
  });

  it("says there have been no searches rather than showing an empty grid", async () => {
    server.use(...dashboardHandlers({ summary: SUMMARY, runs: [] }));
    renderAt("/");
    await waitForRoute("Dashboard");

    const activity = await screen.findByRole("region", { name: /search activity/i });
    expect(within(activity).getByText(/no searches yet/i)).toBeInTheDocument();
    // An empty grid with a "start one above" answer is the empty
    // state; the cap and its line have nothing to say about it.
    expect(within(activity).queryAllByRole("listitem")).toHaveLength(0);
    expect(within(activity).queryByText(/Showing the/)).toBeNull();
  });
});

describe("dashboard — failures and health", () => {
  it("names the backend's reason when the summary cannot be read", async () => {
    server.use(
      http.get("/api/dashboard/summary", () =>
        problem(500, "internal_error", "The dashboard summary could not be read.", {
          trace_id: "trace-dashboard-500",
        }),
      ),
      ...dashboardHandlers(),
    );
    renderAt("/");
    await waitForRoute("Dashboard");

    // The attention area refuses on its own, scoped to its own section, so
    // the same failure is named twice: once for the page's read and once
    // for the part of the page that could not be counted. Neither of them
    // blanks the rest of it.
    const alerts = await screen.findAllByRole("alert");
    const messages = alerts.map((node) => node.textContent ?? "");
    expect(
      messages.filter((text) =>
        text.includes("The dashboard summary could not be read."),
      ),
    ).toHaveLength(2);
    expect(alerts.some((node) => node.textContent?.includes("trace-dashboard-500"))).toBe(
      true,
    );
    // No counts: five zeroes would be five claims nobody made.
    expect(screen.queryByText("New matches")).toBeNull();
  });

  it("announces an unhealthy API while still rendering the page's own data", async () => {
    server.use(
      http.get("/api/health/ready", () =>
        HttpResponse.json(
          {
            type: "https://job-agent.local/problems/internal_error",
            title: "Error",
            status: 503,
            code: "internal_error",
            detail: "The database is not reachable.",
            trace_id: "trace-ready-503",
          },
          { status: 503 },
        ),
      ),
      ...dashboardHandlers(),
    );
    renderAt("/");

    expect(
      await screen.findByText(/the api is not healthy/i, undefined, { timeout: 5_000 }),
    ).toBeInTheDocument();
    expect(screen.getByText(/the database is not reachable/i)).toBeInTheDocument();
    // The page's own data is unaffected and still shown.
    expect(screen.getByText("New matches")).toBeInTheDocument();
  });

  it("sends the candidate to a job search from an empty dashboard", async () => {
    const calls: Array<{ idempotency_key: string }> = [];
    server.use(
      http.post("/api/search", async ({ request }) => {
        const body = (await request.json()) as { idempotency_key: string };
        calls.push(body);
        return HttpResponse.json({
          run_id: "run-1",
          run_key: body.idempotency_key,
          status: "QUEUED",
          replayed: false,
        });
      }),
      ...dashboardHandlers({ summary: { ...SUMMARY, recommendations: [] } }),
    );
    const user = userEvent.setup();
    renderAt("/");
    await waitForRoute("Dashboard");

    await user.click(await screen.findByRole("button", { name: /search jobs/i }));

    await waitFor(() => expect(calls).toHaveLength(1));
    // The key is stable per page, so a retried click joins the same run
    // instead of starting a second one.
    expect(calls[0]?.idempotency_key).toMatch(/^search:/);
    // A run the backend accepted is reported as started, and the page
    // says where its result will appear.
    expect(await screen.findByText(/search started/i)).toBeInTheDocument();
    expect(
      screen.getByText(/show its result in search activity below/i),
    ).toBeInTheDocument();
  });

  it("names a refusal to start a search rather than reporting it as started", async () => {
    server.use(
      http.post("/api/search", () =>
        problem(403, "blocked", "A discovery run is already in progress.", {
          rule: "search.already_running",
        }),
      ),
      ...dashboardHandlers({ summary: { ...SUMMARY, recommendations: [] } }),
    );
    const user = userEvent.setup();
    renderAt("/");
    await waitForRoute("Dashboard");

    await user.click(await screen.findByRole("button", { name: /search jobs/i }));

    // The page carries more than one alert region: the search activity
    // panel reports its own read failure in an alert of its own. The
    // refusal is found by what it says — and it must still be announced
    // as an alert, and never as a started run.
    const refusal = await screen.findByText(/a discovery run is already in progress/i);
    const alert = refusal.closest('[role="alert"]');
    expect(alert).not.toBeNull();
    expect(alert).toHaveTextContent("A discovery run is already in progress.");
    expect(alert).toHaveTextContent("search.already_running");
    expect(screen.queryByText(/search started/i)).toBeNull();
  });
});

describe("dashboard — the instant stop", () => {
  it("shows no banner while the system is running", async () => {
    server.use(...dashboardHandlers({ summary: SUMMARY }));
    renderAt("/");
    await waitForRoute("Dashboard");

    await screen.findByText("New matches");
    expect(screen.queryByText(/applications are stopped/i)).toBeNull();
  });

  it("names the operator's stop file without promising it can be lifted here", async () => {
    server.use(
      http.get("/api/settings/system", () =>
        HttpResponse.json({
          stopped: true,
          trigger: "stop_file",
          stop_file: "/opt/job-agent/STOP",
          stop_state_file: "var/system/stop.json",
        }),
      ),
      ...dashboardHandlers({ summary: SUMMARY }),
    );
    renderAt("/");
    await waitForRoute("Dashboard");

    const banner = await screen.findByText(/applications are stopped/i);
    const alert = banner.closest('[role="alert"]');
    expect(alert).toHaveTextContent(/until that file is removed/i);
    // The banner points at the switch instead of leaving the candidate
    // to work out where a stop is undone.
    expect(
      within(alert as HTMLElement).getByRole("link", { name: /open instant stop/i }),
    ).toHaveAttribute("href", "/settings");
  });

  it("names the candidate's own toggle, which they can lift themselves", async () => {
    server.use(
      http.get("/api/settings/system", () =>
        HttpResponse.json({
          stopped: true,
          trigger: "settings",
          stop_file: "/opt/job-agent/STOP",
          stop_state_file: "var/system/stop.json",
        }),
      ),
      ...dashboardHandlers({ summary: SUMMARY }),
    );
    renderAt("/");
    await waitForRoute("Dashboard");

    const alert = (await screen.findByText(/applications are stopped/i)).closest(
      '[role="alert"]',
    );
    expect(alert).toHaveTextContent(/your instant stop is on/i);
  });

  it("reads the rule out of a refusal to start a search and says what it is", async () => {
    server.use(
      http.post("/api/search", () =>
        problem(
          403,
          "blocked",
          "The system is stopped: the operator's stop file is present.",
          {
            rule: "system_stopped",
          },
        ),
      ),
      ...dashboardHandlers({ summary: { ...SUMMARY, recommendations: [] } }),
    );
    const user = userEvent.setup();
    renderAt("/");
    await waitForRoute("Dashboard");

    await user.click(await screen.findByRole("button", { name: /search jobs/i }));

    // The refusal is the stop, said in the stop's own words rather than
    // "blocked by policy": a stop has an identifiable cause and a place
    // to lift it.
    const refusal = await screen.findByText(/applications are stopped/i);
    const alert = refusal.closest('[role="alert"]');
    expect(alert).toHaveTextContent(/the operator's stop file is present/i);
    expect(alert).toHaveTextContent("system_stopped");
    expect(
      within(alert as HTMLElement).getByRole("link", { name: /open instant stop/i }),
    ).toHaveAttribute("href", "/settings");
  });
});

describe("dashboard — the first run", () => {
  /** A deployment where no CV has been uploaded and no role has been named. */
  function noSetup() {
    return [
      http.get("/api/profile", () =>
        // The backend's own answer when nothing has been extracted yet.
        problem(404, "profile", "no profile yet; upload a CV first"),
      ),
      http.get("/api/settings", () =>
        HttpResponse.json({ ...SETTINGS, included_roles: [] }),
      ),
    ];
  }

  it("names the setup steps that are left, above the search box", async () => {
    server.use(...noSetup(), ...dashboardHandlers({ summary: SUMMARY, runs: [] }));
    renderAt("/");
    await waitForRoute("Dashboard");

    const panel = await screen.findByRole("region", { name: /finish setting up/i });
    // Both missing steps are named, each at the wizard step that answers it.
    expect(
      within(panel).getByRole("link", { name: "Step 1: Upload your CV" }),
    ).toHaveAttribute("href", "/onboarding/1");
    expect(
      within(panel).getByRole("link", { name: "Step 2: Target roles" }),
    ).toHaveAttribute("href", "/onboarding/2");
    expect(
      within(panel).getByRole("link", { name: /start with step 1/i }),
    ).toHaveAttribute("href", "/onboarding/1");
    // An offer, not a gate: the box is still there, and searchable.
    expect(
      screen.getByRole("searchbox", { name: /describe the job/i }),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /search jobs/i })).toBeEnabled();

    // The same offer reaches the empty states: the candidate looking at
    // nothing is the one who most needs to be told what is missing.
    const activity = await screen.findByRole("region", { name: /search activity/i });
    expect(
      within(activity).getByRole("link", { name: /finish setting up/i }),
    ).toHaveAttribute("href", "/onboarding/1");
  });

  it("disappears once the profile and a target role exist", async () => {
    server.use(...noSetup(), ...dashboardHandlers({ summary: SUMMARY, runs: [] }));
    const unfinished = renderAt("/");
    await waitForRoute("Dashboard");
    expect(
      await screen.findByRole("region", { name: /finish setting up/i }),
    ).toBeInTheDocument();
    unfinished.unmount();

    server.use(
      http.get("/api/profile", () => HttpResponse.json(PROFILE)),
      http.get("/api/settings", () =>
        HttpResponse.json({ ...SETTINGS, included_roles: ["Backend Engineer"] }),
      ),
      ...dashboardHandlers({ summary: SUMMARY, runs: [] }),
    );
    // A fresh render reads the finished setup: the panel is gone, and it
    // takes the empty-state link with it.
    renderAt("/");
    await waitForRoute("Dashboard");
    expect(
      await screen.findByRole("region", { name: /search activity/i }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: /finish setting up/i })).toBeNull();
    const activity = await screen.findByRole("region", { name: /search activity/i });
    expect(
      within(activity).queryByRole("link", { name: /finish setting up/i }),
    ).toBeNull();
  });

  it("claims nothing is unfinished when the setup read fails", async () => {
    server.use(
      // A stopped API is not a candidate who never uploaded a CV.
      http.get("/api/profile", () =>
        problem(500, "internal_error", "the profile store is unreachable"),
      ),
      ...dashboardHandlers({ summary: SUMMARY }),
    );
    renderAt("/");
    await waitForRoute("Dashboard");
    expect(
      await screen.findByRole("region", { name: /search activity/i }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: /finish setting up/i })).toBeNull();
  });
});

describe("dashboard — what needs your attention", () => {
  it("counts the work the summary counts, and says what each number counts", async () => {
    server.use(...dashboardHandlers({ summary: SUMMARY }));
    renderAt("/");
    await waitForRoute("Dashboard");

    const area = await screen.findByRole("region", {
      name: /what needs your attention/i,
    });
    const review = within(area).getByText(/application(s)? ready to apply/i);
    expect(review).toHaveTextContent("1");
    expect(within(area).getByText("Counts: READY_FOR_REVIEW")).toBeInTheDocument();
    // The row is a deep link, not a decoration.
    expect(
      within(area).getAllByRole("link", { name: /applications/i })[0],
    ).toHaveAttribute("href", "/applications");

    // Blocked and uncertain work are published under one number, so they
    // are named inside one row rather than counted twice.
    const input = within(area).getByText(/application(s)? needs your input/i);
    expect(input).toHaveTextContent("1");
    expect(
      within(area).getByText("Counts: BLOCKED, SUBMISSION_UNCERTAIN"),
    ).toBeInTheDocument();
  });

  it("lists only the cards that have something in them", async () => {
    server.use(
      ...dashboardHandlers({
        summary: {
          ...SUMMARY,
          ready_to_apply: 2,
          needs_your_input: 0,
        },
      }),
    );
    renderAt("/");
    await waitForRoute("Dashboard");

    const area = await screen.findByRole("region", {
      name: /what needs your attention/i,
    });
    expect(within(area).getByText(/applications ready to apply/i)).toHaveTextContent("2");
    // Nothing is waiting: the row is absent rather than rendered as a zero.
    expect(within(area).queryByText(/needs your input/i)).toBeNull();
    expect(within(area).queryByText("Counts: BLOCKED, SUBMISSION_UNCERTAIN")).toBeNull();
  });

  it("shows a calm state when nothing is waiting", async () => {
    server.use(
      ...dashboardHandlers({
        summary: { ...SUMMARY, ready_to_apply: 0, needs_your_input: 0 },
      }),
    );
    renderAt("/");
    await waitForRoute("Dashboard");

    expect(await screen.findByText(/nothing needs you right now/i)).toBeInTheDocument();
  });

  it("shows a loading state rather than an empty list while the summary is read", async () => {
    const gate = createGate();
    server.use(
      http.get("/api/dashboard/summary", async () => {
        await gate.wait();
        return HttpResponse.json(SUMMARY);
      }),
      ...dashboardHandlers(),
    );
    renderAt("/");

    expect(
      await screen.findByText(/loading what needs your attention/i),
    ).toBeInTheDocument();
    expect(screen.queryByText(/nothing needs you right now/i)).toBeNull();

    gate.release();
    expect(await screen.findByText(/what needs your attention/i)).toBeInTheDocument();
  });

  it("names the failure rather than listing nothing to do", async () => {
    server.use(
      http.get("/api/dashboard/summary", () =>
        problem(500, "internal_error", "The dashboard summary could not be read.", {
          trace_id: "trace-dashboard-500",
        }),
      ),
      ...dashboardHandlers(),
    );
    renderAt("/");
    await waitForRoute("Dashboard");

    const area = await screen.findByRole("region", {
      name: /what needs your attention/i,
    });
    const refusal = within(area).getByRole("alert");
    expect(refusal).toHaveTextContent(/could not be read/i);
    expect(refusal).toHaveTextContent("trace-dashboard-500");
    // "There is nothing to do" and "the number could not be read" are
    // opposite situations for a candidate, so the calm state is not shown.
    expect(within(area).queryByText(/nothing needs you right now/i)).toBeNull();
  });

  it("says a status the summary did not publish is not stated, rather than inventing one", async () => {
    server.use(
      ...dashboardHandlers({
        summary: {
          ...SUMMARY,
          // The backend counts work under this card but published no
          // statuses for it, so the row says what it does not know.
          card_statuses: { ...SUMMARY.card_statuses, needs_your_input: [] },
        },
      }),
    );
    renderAt("/");
    await waitForRoute("Dashboard");

    const area = await screen.findByRole("region", {
      name: /what needs your attention/i,
    });
    expect(within(area).getByText("Counts not stated by the API")).toBeInTheDocument();
  });
});
