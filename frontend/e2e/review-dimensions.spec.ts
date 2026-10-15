/**
 * E2E: the review screen shows the five dimensions (plan 40).
 *
 * The screen a candidate reads before submitting must answer *why* a
 * posting scored as it did in the rubric's own vocabulary, not with one
 * number. This journey drives that screen against a stored v2 analysis
 * and asserts the five dimensions arrive on it: each dimension's name,
 * its 1-5 judgment, the tier its evidence earned, and the evidence or
 * the gap checks that could move it.
 *
 * Like `shell.spec.ts`, this journey runs against the real API and the
 * real dev server: the shared MSW browser fixture's job deliberately
 * stores no rubric, and the dashboard's aggregate contract is not the
 * detail the review screen reads. The three responses the screen's
 * reading of the rubric depends on are therefore served at the network
 * boundary, where they are visible next to the assertions they back,
 * and everything else — the session, the profile, the SSE stream — is
 * the real server's own.
 */

import { expect, test, type Page } from "@playwright/test";

/** The application the review screen is opened on. */
const APPLICATION_ID = "app-1";

/** The job that application targets. */
const JOB_ID = "example-job";

/**
 * The job the review screen describes, as the API sends it for a
 * posting with a stated salary and a stored five-dimension rubric.
 * Fields mirror the API's `JobDetail` response model; the rubric is one
 * dimension of each evidence tier so the journey renders all three.
 */
const JOB_WITH_RUBRIC = {
  id: JOB_ID,
  title: "Senior Backend Engineer",
  company: "Example Labs",
  source: "greenhouse",
  url: "https://boards.example.test/jobs/example-job",
  status: "SCORED",
  remote_type: "REMOTE",
  employment_type: "FULL_TIME",
  seniority: "SENIOR",
  location: ["Cairo, Egypt"],
  tags: ["python", "postgres"],
  posted_at: "2026-10-01T09:00:00Z",
  discovered_at: "2026-10-03T08:00:00Z",
  deadline: null,
  apply_url: "https://boards.example.test/jobs/example-job/apply",
  easy_apply: true,
  salary: {
    original: {
      min: { amount: "90000", currency: "USD" },
      max: { amount: "110000", currency: "USD" },
      currency: "USD",
      period: "YEARLY",
      raw_text: "$90k–$110k",
    },
    normalized: {
      annual: {
        min: { amount: "90000", currency: "USD" },
        max: { amount: "110000", currency: "USD" },
      },
      monthly: {
        min: { amount: "7500", currency: "USD" },
        max: { amount: "9166", currency: "USD" },
      },
    },
    converted: { egp: null, usd: null },
    bonus: null,
    equity_raw: null,
    state: "SALARY_KNOWN",
  },
  fit_score: 82,
  fit_weighted_score: 0.86,
  strengths: ["Python", "PostgreSQL"],
  gaps: ["Kubernetes"],
  fit_dimension_scores: [
    {
      dimension: "cv_match",
      score: 5,
      evidence_tier: "supported",
      evidence: ["fact-python", "6 years of production Python in the CV"],
      gaps: [],
    },
    {
      dimension: "target_alignment",
      score: 4,
      evidence_tier: "partial",
      evidence: ["the posting asks for distributed systems ownership"],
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
  ],
  description_text:
    "Build ingestion pipelines in Python and Go, own them in production, and keep them boring.",
  requirements: ["Python", "PostgreSQL"],
  preferred_requirements: ["Kubernetes"],
  skills: ["Python", "Go", "PostgreSQL"],
  fit_model_version: "fit-1",
  fit_prompt_version: null,
  explanations: [
    {
      kind: "strength",
      text: "Strong Python match: 6 years of production Python in the CV.",
    },
    { kind: "reason", text: "PostgreSQL appears in 3 career facts." },
    { kind: "gap", text: "Kubernetes is not in the CV." },
  ],
};

/** The plan the screen reads, with one grounded answer and one the candidate owns. */
function planBody(overrides: Record<string, unknown> = {}) {
  return {
    job_id: JOB_ID,
    application_id: APPLICATION_ID,
    resume_id: "resume-1",
    mode: "REVIEW_AND_SUBMIT",
    complexity: 3,
    warnings: [],
    fields: [
      {
        field_id: "first_name",
        label: "First name",
        kind: "TEXT",
        required: true,
        category: "personal",
        answer: "Ada",
        origin: "CV_FACT",
        confidence: 0.99,
        evidence_ids: ["fact-name"],
        resume_id: "resume-1",
        options: [],
        step_index: 0,
        section: null,
        note: null,
      },
      {
        field_id: "work_authorization",
        label: "Are you authorized to work in this country?",
        kind: "CHECKBOX",
        required: true,
        category: "work_authorization",
        answer: "",
        origin: "NEEDS_USER",
        confidence: 0,
        evidence_ids: [],
        resume_id: null,
        options: [],
        step_index: 0,
        section: null,
        note: null,
      },
    ],
    ...overrides,
  };
}

/** Serve the three responses the review screen reads its rubric through. */
async function serveReviewScreen(page: Page, job: unknown) {
  await page.route(`**/api/applications/${APPLICATION_ID}`, async (route) => {
    await route.fulfill({
      json: {
        application_id: APPLICATION_ID,
        status: "READY_FOR_REVIEW",
        mode: "REVIEW_AND_SUBMIT",
        dry_run: false,
        plan: planBody(),
        checkpoint: null,
        pause: null,
        steps_filled: [0],
        fields_filled: ["first_name"],
        attachments: ["resume-1"],
        screenshots: [],
      },
    });
  });
  await page.route(`**/api/applications/${APPLICATION_ID}/answers`, async (route) => {
    await route.fulfill({ json: { application_id: APPLICATION_ID, answers: [] } });
  });
  await page.route(`**/api/jobs/${JOB_ID}`, async (route) => {
    await route.fulfill({ json: job });
  });
}

/** The moment the screen's job has been read: its title in the header. */
async function waitForJobHeader(page: Page) {
  await expect(
    page.getByRole("heading", { level: 1, name: "Senior Backend Engineer" }),
  ).toBeVisible();
}

test.describe("review screen dimensions", () => {
  test("shows the five dimensions beside the fit score", async ({ page }) => {
    await serveReviewScreen(page, JOB_WITH_RUBRIC);
    await page.goto(`/applications/${APPLICATION_ID}/review`);
    await waitForJobHeader(page);

    const summary = page.getByRole("region", { name: "Job" });
    await expect(summary.getByText("82% fit")).toBeVisible();

    const dimensions = summary.getByRole("list", { name: "Fit dimensions" });
    await expect(dimensions).toBeVisible();
    // Five judgments, in the rubric's own vocabulary.
    await expect(dimensions.locator("> li")).toHaveCount(5);
    for (const label of [
      "CV match",
      "Target alignment",
      "Compensation",
      "Cultural signals",
      "Red flags",
    ]) {
      await expect(dimensions.getByText(label, { exact: true })).toBeVisible();
    }

    // Each judgment's 1-5 score and its evidence tier: every tier the
    // rubric defines is on screen, so a dimension scored on no evidence
    // is never presented as one that was checked.
    await expect(dimensions.getByText("5 of 5").first()).toBeVisible();
    await expect(dimensions.getByText("supported").first()).toBeVisible();
    await expect(dimensions.getByText("partial").first()).toBeVisible();
    await expect(dimensions.getByText("unknown")).toBeVisible();

    // The evidence the judgment traces to, as the analysis stored it.
    const cvMatch = dimensions.locator("> li", { hasText: "CV match" });
    await expect(cvMatch.getByRole("list", { name: /cv match evidence/i })).toContainText(
      "fact-python",
    );

    // And the checks that could move a score: a judgment the candidate
    // cannot question is a judgment they cannot act on.
    const target = dimensions.locator("> li", { hasText: "Target alignment" });
    await expect(
      target.getByRole("list", { name: /target alignment gaps/i }),
    ).toContainText("the posting names no target seniority to check against");
  });

  test("says the analysis carried no rubric rather than inventing dimensions", async ({
    page,
  }) => {
    // A v1 analysis stores no rubric, and the backend answers with an
    // empty list. Five invented zeroes would be a verdict nobody made.
    const { fit_dimension_scores: _omit, ...jobWithoutRubric } = JOB_WITH_RUBRIC;
    await serveReviewScreen(page, jobWithoutRubric);
    await page.goto(`/applications/${APPLICATION_ID}/review`);
    await waitForJobHeader(page);

    const summary = page.getByRole("region", { name: "Job" });
    await expect(
      summary.getByText(/the stored analysis carried no five-dimension rubric/i),
    ).toBeVisible();
    // No invented dimension, score or tier anywhere on the screen.
    await expect(page.getByRole("list", { name: "Fit dimensions" })).toHaveCount(0);
    await expect(page.getByText(/of 5/)).toHaveCount(0);
  });
});
