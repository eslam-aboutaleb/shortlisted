/**
 * E2E: the candidate's "not interested" decision (plan 41, workstream B).
 *
 * The browser-only "skip" lived in the query cache and died on reload, so
 * the journey that replaced it is the one this file walks: mark a posting
 * not interested, watch it leave the list, reload, watch it stay gone,
 * restore it from its details, watch it come back.
 *
 * The thing under test is the server's, so the fake server lives in the
 * Node process running Playwright rather than in the page: a reload
 * re-reads it, which is the whole difference between "dismissed" and
 * "hidden until I reload". `page.route` is the mechanism - MSW is left
 * off, so every request the SPA makes reaches the network this file owns,
 * and an endpoint it does not know about falls through to the real dev
 * server rather than failing the page.
 */

import { expect, test, type Page } from "@playwright/test";

/** One posting, in the shape the jobs API sends it. */
interface Job {
  id: string;
  title: string;
  company: string;
  source: string;
  url: string;
  status: string;
  remote_type: string | null;
  employment_type: string | null;
  seniority: string | null;
  location: string[];
  tags: string[];
  posted_at: string | null;
  discovered_at: string;
  deadline: string | null;
  apply_url: string | null;
  easy_apply: boolean | null;
  salary: unknown;
  fit_score: number | null;
  fit_weighted_score: number | null;
  strengths: string[];
  gaps: string[];
  not_interested: Decision | null;
}

/** The candidate's own decision as the server holds it. */
interface Decision {
  reason: string | null;
  decided_at: string;
}

function job(
  overrides: Partial<Job> & { id: string; title: string; company: string },
): Job {
  return {
    source: "greenhouse",
    url: `https://boards.example.test/jobs/${overrides.id}`,
    status: "SCORED",
    remote_type: "FULLY_REMOTE",
    employment_type: "FULL_TIME",
    seniority: "SENIOR",
    location: ["Cairo, Egypt"],
    tags: ["python"],
    posted_at: "2026-10-01T09:00:00.000Z",
    discovered_at: "2026-10-03T08:00:00.000Z",
    deadline: null,
    apply_url: null,
    easy_apply: true,
    salary: null,
    fit_score: 82,
    fit_weighted_score: 0.86,
    strengths: ["Python"],
    gaps: ["Kubernetes"],
    not_interested: null,
    ...overrides,
  };
}

const POSTINGS: readonly Job[] = [
  job({
    id: "job-one",
    title: "Senior Backend Engineer",
    company: "Example Labs",
  }),
  job({ id: "job-two", title: "Platform Engineer", company: "Quiet Harbor" }),
];

/**
 * What the fake server believes, per job id.
 *
 * Module state on purpose: a reload re-reads it, so the only way this
 * journey can pass is the decision having been sent somewhere that
 * outlived the page.
 */
const decisions = new Map<string, Decision>();

function withDecision(posting: Job): Job {
  const decision = decisions.get(posting.id);
  return decision ? { ...posting, not_interested: decision } : posting;
}

/** Serve the endpoints the jobs list and the job details screen read. */
async function stubApi(page: Page): Promise<void> {
  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    const method = request.method();

    if (method === "GET" && path === "/api/auth/session") {
      return route.fulfill({
        json: {
          mode: "local_single_user",
          required: false,
          authenticated: true,
          candidate_id: "e2e-candidate",
          display_name: "Candidate",
        },
      });
    }

    if (method === "GET" && path === "/api/health/ready") {
      return route.fulfill({
        json: {
          status: "ready",
          dependencies: [
            { name: "database", healthy: true, latency_ms: 2 },
            { name: "redis", healthy: true, latency_ms: 1 },
            { name: "llm_gateway", healthy: true, latency_ms: 3 },
          ],
          checked_at: new Date().toISOString(),
        },
      });
    }

    // The listing is the server's answer, so a dismissed posting is
    // simply not in it - exactly what the real endpoint does.
    if (method === "GET" && path === "/api/jobs") {
      return route.fulfill({
        json: {
          items: POSTINGS.filter((posting) => !decisions.has(posting.id)).map(
            withDecision,
          ),
          next_cursor: null,
          has_more: false,
        },
      });
    }

    const decisionPath = /^\/api\/jobs\/([^/]+)\/not-interested$/.exec(path);
    if (decisionPath !== null && method === "POST") {
      const jobId = decodeURIComponent(decisionPath[1] ?? "");
      // A dismissal from the list sends no body at all, and one from the
      // details screen may send only whitespace: both mean no reason.
      const raw = request.postData();
      const body: { reason?: string | null } = raw
        ? (JSON.parse(raw) as { reason?: string | null })
        : {};
      // A blank reason is no reason at all, which is what the backend
      // stores and what the detail screen must then quote.
      const reason = body.reason?.trim() ? body.reason.trim() : null;
      const decision: Decision = { reason, decided_at: new Date().toISOString() };
      decisions.set(jobId, decision);
      return route.fulfill({
        json: { job_id: jobId, not_interested: true, ...decision },
      });
    }
    if (decisionPath !== null && method === "DELETE") {
      const jobId = decodeURIComponent(decisionPath[1] ?? "");
      decisions.delete(jobId);
      return route.fulfill({
        json: { job_id: jobId, not_interested: false, reason: null, decided_at: null },
      });
    }

    const detailPath = /^\/api\/jobs\/([^/]+)$/.exec(path);
    if (detailPath !== null && method === "GET") {
      const jobId = decodeURIComponent(detailPath[1] ?? "");
      const posting = POSTINGS.find((candidate) => candidate.id === jobId);
      if (posting === undefined) {
        return route.fulfill({
          status: 404,
          json: { code: "job_not_found", detail: "No such job" },
        });
      }
      return route.fulfill({
        json: {
          ...withDecision(posting),
          description_text:
            "Build ingestion pipelines in Python and Go, own them in production, and keep them boring.",
          requirements: ["Python", "PostgreSQL"],
          preferred_requirements: ["Kubernetes"],
          skills: ["Python", "Go", "PostgreSQL"],
          fit_model_version: "fit-1",
          fit_prompt_version: null,
          explanations: [],
        },
      });
    }

    if (method === "GET" && path === "/api/applications") {
      return route.fulfill({ json: { items: [], next_cursor: null, has_more: false } });
    }

    return route.fallback();
  });
}

test.beforeEach(async ({ page }) => {
  // One candidate's decisions, none of them anybody else's: the journey
  // starts from a server that has recorded nothing.
  decisions.clear();
  await stubApi(page);
});

test.describe("the candidate's not-interested decision", () => {
  test("a dismissed posting stays dismissed across a reload, and restoring returns it", async ({
    page,
  }) => {
    await page.goto("/jobs");
    await expect(page.getByRole("heading", { level: 1, name: "Jobs" })).toBeVisible();
    const cardOne = page.getByRole("heading", { name: "Senior Backend Engineer" });
    await expect(cardOne).toBeVisible();
    await expect(page.getByRole("heading", { name: "Platform Engineer" })).toBeVisible();

    // 1. Dismiss one posting. The decision is the candidate's and the
    //    posting itself is unchanged, which the action says out loud.
    await page
      .getByRole("button", {
        name: "Not interested in Senior Backend Engineer at Example Labs",
      })
      .click();

    // 2. It leaves the list, because the server stops offering it - and
    //    the candidate is told what that means before it does.
    await expect(
      page.getByText(
        /Dismissed Senior Backend Engineer\. It will not appear in your list or recommendations/,
      ),
    ).toBeVisible();
    await expect(cardOne).toBeHidden();
    await expect(page.getByRole("heading", { name: "Platform Engineer" })).toBeVisible();

    // 3. A reload is the whole point: the decision was never in this
    //    browser to lose, so the posting is still gone.
    await page.reload();
    await expect(cardOne).toBeHidden();
    await expect(page.getByRole("heading", { name: "Platform Engineer" })).toBeVisible();

    // 4. Restore it from the posting's own details, which is where a
    //    dismissed posting is reachable now that the list excludes it.
    await page.goto("/jobs/job-one");
    await expect(page.getByText("You marked this posting not interested.")).toBeVisible();
    await expect(
      page.getByText(
        /The server remembers the decision, so this posting stays out of your jobs list/,
      ),
    ).toBeVisible();
    await page
      .getByRole("button", { name: "Restore Senior Backend Engineer at Example Labs" })
      .click();

    // 5. Undo is a decision removed, not a flag flipped: the posting is
    //    offered again, and the details screen says so.
    await expect(
      page.getByRole("button", { name: /^Not interested in Senior Backend Engineer/ }),
    ).toBeVisible();
    await expect(
      page.getByRole("heading", { level: 1, name: "Job details" }),
    ).toBeVisible();

    // 6. And the list has it back, with its own status intact.
    await page.goto("/jobs");
    await expect(cardOne).toBeVisible();
    await expect(page.getByRole("heading", { name: "Platform Engineer" })).toBeVisible();
  });

  test("the reason the candidate gave travels with the decision", async ({ page }) => {
    await page.goto("/jobs/job-two");
    await expect(
      page.getByRole("heading", { level: 1, name: "Job details" }),
    ).toBeVisible();

    // The details screen is where a reason can be given; a blank one
    // records no reason at all.
    await page.getByLabel("Why is it not for you? (optional)").fill("   ");
    await page
      .getByRole("button", { name: /^Not interested in Platform Engineer/ })
      .click();
    await expect(page.getByText("You marked this posting not interested.")).toBeVisible();
    await expect(page.getByText("Reason:")).toBeHidden();

    await page.reload();
    await expect(page.getByText("You marked this posting not interested.")).toBeVisible();

    await page.getByRole("button", { name: /^Restore Platform Engineer/ }).click();
    await expect(
      page.getByRole("button", { name: /^Not interested in Platform Engineer/ }),
    ).toBeVisible();

    // With a reason, the decision quotes the candidate's own words back.
    await page
      .getByLabel("Why is it not for you? (optional)")
      .fill("The commute is not workable");
    await page
      .getByRole("button", { name: /^Not interested in Platform Engineer/ })
      .click();
    await expect(page.getByText("Reason: The commute is not workable.")).toBeVisible();

    await page.goto("/jobs");
    await expect(
      page.getByRole("heading", { name: "Senior Backend Engineer" }),
    ).toBeVisible();
    await expect(page.getByRole("heading", { name: "Platform Engineer" })).toBeHidden();
  });
});
