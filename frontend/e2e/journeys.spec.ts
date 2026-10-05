/**
 * Critical E2E journeys (eng. spec §59), MSW-backed.
 *
 * Journey 1 (new user) runs end-to-end today: the
 * onboarding wizard is built (steps 1-5), and the
 * journey drives it against the MSW contracts -
 * upload, extraction, configuration, and the
 * settings round-trip on completion.
 *
 * Journeys 2-7 need the pages F2 (dashboard/jobs),
 * F4 (application review) and F5 (browser execution)
 * build. They are declared now - with the exact
 * journey from the plan - and enable when those
 * phases land; the routes they navigate to already
 * exist as placeholders.
 */

import { expect, test, type Page } from "@playwright/test";

/** Opt the page into the MSW worker before any app code runs. */
async function enableMocking(page: Page) {
  await page.addInitScript(() => {
    window.localStorage.setItem("job-agent.msw", "on");
  });
}

const CV = "e2e/fixtures/cv.pdf";

test.describe("critical journeys", () => {
  test("journey 1 - new user: open app, upload CV, configure search, finish onboarding", async ({
    page,
  }) => {
    await enableMocking(page);

    // 1. Open the app as a new user: the wizard's
    //    first step is the entry point.
    await page.goto("/onboarding/1");
    await expect(
      page.getByRole("heading", { level: 2, name: "Upload your CV" }),
    ).toBeVisible();

    // 2. Upload the CV. The upload reports progress
    //    and the extraction is polled; with MSW the
    //    round-trip is instant, so the journey waits
    //    for the review the flow lands on.
    await page.setInputFiles("#cv-file", CV);
    await expect(page.getByTestId("extraction-review")).toBeVisible();
    // The extracted profile is shown for review.
    await expect(page.getByText("Eslam Aboutaleb")).toBeVisible();

    // 3. Configure the search: target roles.
    await page.getByRole("button", { name: "Continue" }).click();
    await expect(
      page.getByRole("heading", { level: 2, name: "What roles are you targeting?" }),
    ).toBeVisible();
    await page.getByLabel("Target role").fill("Frontend Engineer");
    await page.getByRole("button", { name: "Add role" }).click();
    await expect(page.getByTestId("role-list")).toBeVisible();
    await expect(page.getByLabel("Role 1")).toHaveValue("Frontend Engineer");

    // 4. Locations and remote type.
    await page.getByRole("button", { name: "Continue" }).click();
    await expect(
      page.getByRole("heading", { level: 2, name: "Where will you work?" }),
    ).toBeVisible();
    await page.getByLabel("Location").fill("Cairo");
    await page.getByRole("button", { name: "Add location" }).click();
    await expect(page.getByTestId("location-list")).toBeVisible();
    await page.getByLabel("Global").check();

    // 5. Salary expectations.
    await page.getByRole("button", { name: "Continue" }).click();
    await expect(page.getByRole("heading", { level: 2, name: /salary/i })).toBeVisible();
    await page.getByLabel("Minimum salary in EGP").fill("40000");
    await page.getByLabel("Minimum salary in USD").fill("20000");

    // 6. Limits (defaults are valid).
    await page.getByRole("button", { name: "Continue" }).click();
    await expect(
      page.getByRole("heading", { level: 2, name: /applications/i }),
    ).toBeVisible();
    await page.getByRole("button", { name: "Continue" }).click();

    // 7. Excluded companies (both lists optional, so
    //    nothing is added here).
    await expect(
      page.getByRole("heading", { level: 2, name: /companies to exclude/i }),
    ).toBeVisible();
    await page.getByLabel("Excluded company").fill("Noisy Agency");
    await page.getByRole("button", { name: "Add excluded company" }).click();
    await expect(page.getByLabel("Excluded company 1")).toHaveValue("Noisy Agency");
    await page.getByRole("button", { name: "Continue" }).click();

    // 8. Advanced filters: one technology and the
    //    permissive default on everything else.
    await expect(
      page.getByRole("heading", { level: 2, name: /filters to add/i }),
    ).toBeVisible();
    await page.getByLabel("Required technology").fill("Python");
    await page.getByRole("button", { name: "Add technology" }).click();
    await expect(page.getByRole("list", { name: "Required technologies" })).toContainText(
      "Python",
    );
    await page.getByRole("button", { name: "Continue" }).click();

    // 9. Review, then start the search: the wizard
    //    reads the stored settings, merges its fields
    //    in, writes them back, and queues a run.
    await expect(
      page.getByRole("heading", { level: 2, name: /review your preferences/i }),
    ).toBeVisible();
    // The review reads the draft back, so every answer made above is
    // on screen before anything is written.
    await expect(page.getByText("Frontend Engineer")).toBeVisible();
    await expect(page.getByText("Noisy Agency")).toBeVisible();
    await expect(page.getByText("Python")).toBeVisible();
    await page.getByRole("button", { name: "Start job search" }).click();

    // 10. Completion: the preferences are saved, the run is
    //     queued, and the user is told what happens next.
    await expect(
      page.getByRole("heading", { level: 1, name: "Onboarding complete" }),
    ).toBeVisible();
    await expect(page.getByText(/your search preferences are saved/i)).toBeVisible();

    // 8. The dashboard is the landing point. (Discovery
    //    itself - "start discovery, see jobs" - is the
    //    F2 dashboard; until it lands the journey ends
    //    at the dashboard shell.)
    await page.getByRole("link", { name: "Go to the dashboard" }).click();
    await expect(
      page.getByRole("heading", { level: 1, name: "Dashboard" }),
    ).toBeVisible();
  });

  test("journey 1 - a mid-wizard reload resumes where the candidate left off", async ({
    page,
  }) => {
    await enableMocking(page);
    await page.goto("/onboarding/2");
    await page.getByLabel("Target role").fill("Backend Engineer");
    await page.getByRole("button", { name: "Add role" }).click();

    // A reload restores the draft from sessionStorage:
    // the role survives the reload.
    await page.reload();
    await expect(page.getByLabel("Role 1")).toHaveValue("Backend Engineer");

    // The restore notice is announced on the first
    // step, with a way to start over.
    await page.getByRole("link", { name: "CV upload" }).click();
    await expect(page.getByText(/resumed from where you left off/i)).toBeVisible();
    await expect(page.getByRole("button", { name: "Start over" })).toBeVisible();
  });
});

test.describe("blocked on F2/F4/F5 (pages not built yet)", () => {
  // The journeys below are the plan's critical paths.
  // They navigate to routes that exist as placeholders
  // until their phase lands; they are skipped rather
  // than asserted against placeholder content, because
  // a placeholder cannot exercise the journey.

  test.skip("journey 2 - job filtering: excluded company removed, below-floor salary removed, correct role retained", async () => {
    // Needs the F2 jobs list (GET /api/jobs with the
    // search matrix applied server-side).
  });

  test.skip("journey 3 - application preparation: select job, prepare, resume selected, review screen", async () => {
    // Needs F2 job details (Prepare Application) and
    // the F4 review screen.
  });

  test.skip("journey 4 - form filling: fields extracted, deterministic fields populated, AI answer generated and validated", async () => {
    // Needs the F4 review screen with the extracted
    // form model and answer generation.
  });

  test.skip("journey 5 - unknown question: workflow pauses, UI displays the user action, user answers, workflow resumes", async () => {
    // Needs the F5 browser view and its interrupt flow.
  });

  test.skip("journey 6 - OTP: workflow pauses, user enters OTP, workflow continues", async () => {
    // Needs the F5 browser view and its OTP interrupt.
  });

  test.skip("journey 7 - submission approval: review, edit answer, approve, submit, success detected, application recorded", async () => {
    // Needs the F4 review screen (approve then submit
    // round-trip) and the applications list.
  });
});
