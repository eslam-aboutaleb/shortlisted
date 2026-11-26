/**
 * Acceptance: the minimal first-value onboarding path, against the real
 * backend, the real worker and the fake ATS (issue #37).
 *
 * Two essential actions - a CV and a description of the work - reach a
 * durable search run with real stored job IDs. Optional settings never
 * block; a missing source is named, never faked; legacy deep links and
 * drafts survive; a failed extraction recovers without invented facts;
 * one browser's draft never leaks into another session.
 *
 * Each test runs as its own fresh candidate (`/api/acceptance/candidate`),
 * so no test inherits another's profile, settings or jobs even though the
 * suite shares one database.
 */

import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { randomUUID } from "node:crypto";
import { resolve } from "node:path";
import type { SearchSettings } from "@/lib/api";

const CV_PATH = resolve(import.meta.dirname, "fixtures/acceptance-cv.pdf");
const ATS = process.env.ACCEPTANCE_ATS_BROWSER_URL ?? "http://127.0.0.1:18931";
const DRAFT_KEY = "job-agent.onboarding.draft.v1";

type RunList = { items: { run_key: string; status: string }[] };
type JobList = { items: { id: string; title: string; company: string }[] };
type Profile = { full_name: string; original_resume_id: string | null };

/** Move the backend's single local user to a fresh candidate. */
async function useFreshCandidate(request: APIRequestContext): Promise<string> {
  const candidateId = randomUUID();
  const response = await request.post(`/api/acceptance/candidate/${candidateId}`);
  expect(response.ok()).toBe(true);
  return candidateId;
}

/** Upload the acceptance CV through the real API; returns the resume id. */
async function uploadCv(request: APIRequestContext): Promise<string> {
  const response = await request.post("/api/resumes", {
    multipart: {
      file: {
        name: "acceptance-cv.pdf",
        mimeType: "application/pdf",
        buffer: readFileSync(CV_PATH),
      },
    },
  });
  expect(response.status()).toBe(201);
  return ((await response.json()) as { id: string }).id;
}

/** The extraction runs on the worker; poll the profile until it lands. */
async function awaitProfile(request: APIRequestContext): Promise<Profile> {
  let profile: Profile | null = null;
  await expect
    .poll(
      async () => {
        const response = await request.get("/api/profile");
        if (!response.ok()) return null;
        profile = (await response.json()) as Profile;
        return profile.full_name;
      },
      { timeout: 60_000 },
    )
    .toBe("Amr Example");
  return profile as unknown as Profile;
}

/** Wait for the newest discovery run to finish, successfully. */
async function awaitCompletedRun(request: APIRequestContext): Promise<void> {
  await expect
    .poll(
      async () => {
        const data = (await (await request.get("/api/discovery/runs")).json()) as RunList;
        return data.items[0]?.status ?? "NONE";
      },
      { timeout: 90_000 },
    )
    .toBe("COMPLETED");
}

async function recordedSubmissions(request: APIRequestContext): Promise<unknown[]> {
  const response = await request.get(`${ATS}/recorded-submissions`);
  expect(response.ok()).toBe(true);
  return (await response.json()) as unknown[];
}

/** Seed a draft the way a browser left it, before any app code runs. */
async function seedDraft(page: Page, draft: Record<string, unknown>): Promise<void> {
  await page.addInitScript(
    ([key, value]) => window.sessionStorage.setItem(key as string, value as string),
    [DRAFT_KEY, JSON.stringify(draft)],
  );
}

test.beforeEach(async ({ request }) => {
  // Every test starts with the fixture source enabled and the scripted
  // extraction healthy; a test that needs them broken breaks them itself.
  await request.post("/api/connections/search/configure", { data: { enabled: true } });
  await request.post("/api/acceptance/extraction/failure/false");
});

test("two_actions_to_search", async ({ page, request }) => {
  test.setTimeout(180_000);
  await useFreshCandidate(request);

  // Action 1: the CV.
  await page.goto("/onboarding/1");
  await page.setInputFiles("#cv-file", CV_PATH);
  await expect(page.getByTestId("extraction-review")).toBeVisible({ timeout: 90_000 });
  // The extracted facts are shown for review before anything else happens.
  await expect(page.getByText("Amr Example")).toBeVisible();
  await expect(page.getByText("Built the semantic search service")).toBeVisible();

  // Action 2: describe the work. No other wizard page is asked for.
  await page.getByRole("button", { name: "Continue" }).click();
  await page.getByLabel("Desired work").fill("remote AI engineer");
  await page.getByRole("button", { name: "Use this description" }).click();
  const preflight = page.getByTestId("preflight-panel");
  await expect(preflight).toContainText("Target role set.");
  await expect(preflight).toContainText("A search source is operational.");

  // Start: the run is durable - persisted, then completed - and the
  // jobs it stores are real rows with real IDs.
  await page.getByRole("button", { name: "Start job search" }).click();
  await expect(
    page.getByRole("heading", { level: 1, name: "Onboarding complete" }),
  ).toBeVisible();
  await awaitCompletedRun(request);
  const jobs = (await (await request.get("/api/jobs")).json()) as JobList;
  expect(jobs.items.length).toBeGreaterThan(0);
  expect(jobs.items.map((job) => job.title)).toContain("Python Engineer");
  const stored = await request.get(`/api/jobs/${jobs.items[0]!.id}`);
  expect(stored.ok()).toBe(true);

  // Preparation is not submission: the fake ATS recorded nothing.
  expect(await recordedSubmissions(request)).toEqual([]);
});

test("optional_settings_not_blocking", async ({ page, request }) => {
  test.setTimeout(180_000);
  await useFreshCandidate(request);
  await uploadCv(request);
  const profile = await awaitProfile(request);

  // Salary, locations, exclusions and filters stay untouched: the
  // Preferences expander is never opened, the preferences page never
  // visited.
  await seedDraft(page, {
    resumeId: profile.original_resume_id,
    resumeFilename: "acceptance-cv.pdf",
    profile,
    includedRoles: ["remote AI engineer"],
  });
  await page.goto("/onboarding/2");
  await expect(
    page.getByRole("heading", { level: 2, name: "Describe the work you want" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Start job search" }).click();
  await expect(
    page.getByRole("heading", { level: 1, name: "Onboarding complete" }),
  ).toBeVisible();

  // The run starts with review-only submission, whatever the server's
  // stored default was: the fast path never selects auto-submit.
  const settings = (await (await request.get("/api/settings")).json()) as SearchSettings;
  expect(settings.limits.submit).toBe(0);
  expect(settings.included_roles).toContain("remote AI engineer");
  await expect(
    page.getByText(/applications are prepared for review only/i),
  ).toBeVisible();

  await awaitCompletedRun(request);
  expect(await recordedSubmissions(request)).toEqual([]);
});

test("no_source_shows_truthful_preflight", async ({ page, request }) => {
  test.setTimeout(180_000);
  await useFreshCandidate(request);
  await uploadCv(request);
  const profile = await awaitProfile(request);
  await request.post("/api/connections/search/configure", { data: { enabled: false } });

  await seedDraft(page, {
    resumeId: profile.original_resume_id,
    resumeFilename: "acceptance-cv.pdf",
    profile,
    includedRoles: ["remote AI engineer"],
  });
  await page.goto("/onboarding/2");

  // The preflight names the missing requirement and the action, before
  // any search is attempted.
  const preflight = page.getByTestId("preflight-panel");
  await expect(preflight).toContainText("No search source is operational yet.");
  await expect(
    preflight.getByRole("link", { name: "Connect a source in Connections" }),
  ).toBeVisible();

  // Starting is refused with the backend's own reason; nothing pretends
  // to run, and no jobs appear.
  await page.getByRole("button", { name: "Start job search" }).click();
  const refusal = page.getByRole("alert");
  await expect(refusal).toContainText("The search could not start");
  await expect(refusal).toContainText(/your preferences were saved/i);
  await expect(
    page.getByRole("heading", { level: 1, name: "Onboarding complete" }),
  ).toHaveCount(0);
  const jobs = (await (await request.get("/api/jobs")).json()) as JobList;
  expect(jobs.items).toEqual([]);

  // The preferences survived the refusal, and a later retry runs.
  const settings = (await (await request.get("/api/settings")).json()) as SearchSettings;
  expect(settings.included_roles).toContain("remote AI engineer");
  await request.post("/api/connections/search/configure", { data: { enabled: true } });
  await page.getByRole("button", { name: "Try the search again" }).click();
  await expect(
    page.getByRole("heading", { level: 1, name: "Onboarding complete" }),
  ).toBeVisible();
  await awaitCompletedRun(request);
  const after = (await (await request.get("/api/jobs")).json()) as JobList;
  expect(after.items.length).toBeGreaterThan(0);
});

test("legacy_draft_and_deep_links_survive", async ({ page, request }) => {
  test.setTimeout(120_000);
  await useFreshCandidate(request);
  await uploadCv(request);
  const profile = await awaitProfile(request);

  // A draft the retired eight-step funnel left behind: its answers use
  // the same field names, because the draft was never versioned away.
  await seedDraft(page, {
    resumeId: profile.original_resume_id,
    resumeFilename: "acceptance-cv.pdf",
    profile,
    includedRoles: ["Backend Engineer"],
    excludedCompanies: ["Noisy Agency"],
  });

  // The old step-6 link lands on the exclusions section of the
  // preferences page, with the excluded company intact.
  await page.goto("/onboarding/6");
  await expect(page).toHaveURL(/\/onboarding\/preferences#exclusions$/);
  await expect(
    page.getByRole("heading", { level: 1, name: "Search preferences" }),
  ).toBeVisible();
  await expect(page.getByLabel("Excluded company 1")).toHaveValue("Noisy Agency");

  // Back in the wizard, nothing the draft held was discarded: the CV is
  // still the extracted one and the target role is still set.
  await page.goto("/onboarding/1");
  await expect(page.getByTestId("extraction-review")).toBeVisible();
  await expect(page.getByText("Amr Example")).toBeVisible();
  await page.goto("/onboarding/2");
  await expect(page.getByTestId("preflight-panel")).toContainText("Target role set.");
  await expect(page.getByTestId("preflight-panel")).toContainText(
    "CV uploaded and facts extracted.",
  );
});

test("cv_extract_failure_recoverable", async ({ page, request }) => {
  test.setTimeout(180_000);
  await useFreshCandidate(request);

  // The parser is failed before the upload: the extraction the upload
  // enqueues fails on the worker, and no profile is fabricated.
  await request.post("/api/acceptance/extraction/failure/true");
  const resumeId = await uploadCv(request);
  // Give the worker its lap, then prove the failure stayed honest:
  // no profile, and the candidate is never shown invented facts.
  await page.waitForTimeout(5_000);
  expect((await request.get("/api/profile")).status()).toBe(404);

  // The failure reaches the candidate: a wizard polling for this CV's
  // profile reads the failure the worker recorded on the resume and
  // says so, instead of waiting out its parse timeout.
  await seedDraft(page, { resumeId, resumeFilename: "acceptance-cv.pdf" });
  await page.goto("/onboarding/1");
  await expect(page.getByText("Profile extraction failed")).toBeVisible({
    timeout: 30_000,
  });
  await expect(page.getByTestId("parse-failure-detail")).toContainText(
    "scripted extraction failure",
  );

  // Recovery: the parser heals, the candidate retries from the same
  // panel, and the extraction completes for real.
  await request.post("/api/acceptance/extraction/failure/false");
  await page.getByRole("button", { name: "Retry extraction" }).click();
  await expect(page.getByTestId("extraction-review")).toBeVisible({ timeout: 90_000 });

  // Every fact carries the CV's own evidence; nothing was invented to
  // fill the gap the failed attempt left.
  await expect(page.getByText("Amr Example")).toBeVisible();
  const facts = (await (await request.get("/api/profile/facts")).json()) as {
    title: string;
    evidence: { excerpt: string }[];
    origin: string;
  }[];
  expect(facts.length).toBeGreaterThan(0);
  for (const fact of facts) {
    expect(fact.origin.toUpperCase()).toBe("CV");
    expect(fact.evidence.length).toBeGreaterThan(0);
  }
  await expect(page.getByText(/10 years of experience/i)).toHaveCount(0);

  // Manual correction: the review is editable per section, and the edit
  // reaches the stored profile.
  const contactSection = page
    .locator("div.rounded-lg")
    .filter({ has: page.getByRole("heading", { level: 4, name: "Contact" }) });
  await contactSection.getByRole("button", { name: "Edit" }).click();
  await page.getByLabel("Full name").fill("Amr Corrected");
  await contactSection.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText("Saved to your profile").first()).toBeVisible();
  const corrected = (await (await request.get("/api/profile")).json()) as Profile;
  expect(corrected.full_name).toBe("Amr Corrected");
});

test("multi_account_privacy", async ({ page, browser, request }) => {
  test.setTimeout(120_000);
  await useFreshCandidate(request);
  await uploadCv(request);
  await awaitProfile(request);

  // A's browser session holds an in-progress draft.
  await page.goto("/onboarding/2");
  await page.getByLabel("Desired work").fill("Platform Engineer");
  await page.getByRole("button", { name: "Use this description" }).click();
  await expect(page.getByTestId("preflight-panel")).toContainText("Target role set.");

  // Another session - the other side of a shared machine, or another
  // account on this one - never sees A's draft.
  const contextB = await browser.newContext({ baseURL: "http://127.0.0.1:15178" });
  const pageB = await contextB.newPage();
  await pageB.goto("/onboarding/2");
  await expect(pageB.getByTestId("preflight-panel")).toContainText(
    "Describe the work you want, or add a target role.",
  );
  await expect(pageB.getByTestId("preflight-panel")).not.toContainText(
    "Target role set.",
  );

  // Clearing A's draft (Start over) removes the local answers only: A's
  // extracted profile, held server-side, is untouched.
  await page.goto("/onboarding/1");
  await page.getByRole("button", { name: "Start over" }).click();
  await expect(page.getByText(/resumed from where you left off/i)).toHaveCount(0);
  const profileA = (await (await request.get("/api/profile")).json()) as Profile;
  expect(profileA.full_name).toBe("Amr Example");

  // And the candidate the backend was moved to has no profile at all:
  // nothing of A's leaked sideways while the sessions overlapped.
  await request.post(`/api/acceptance/candidate/${randomUUID()}`);
  expect((await request.get("/api/profile")).status()).toBe(404);
  await contextB.close();
});
