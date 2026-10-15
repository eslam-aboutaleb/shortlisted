/**
 * Error-path E2E (eng. spec §60).
 *
 * Every scenario is steered through MSW: the test
 * sends the `x-test-scenario` request header, and
 * the shared handlers answer with the failure the
 * backend would produce. The app under test is the
 * real app - it does not know it is being tested.
 *
 * The contract: a failure never renders as a blank
 * screen or a generic "something went wrong". The
 * UI names the reason - a trace id for server
 * errors, the network problem for an unreachable
 * API, the specific message for a malformed body,
 * the rule for a policy refusal.
 *
 * The F2/F4/F5 error codes (expired job, duplicate
 * application, submission-uncertain) are asserted
 * at the component level in
 * `src/components/ui/page-states.test.tsx`
 * because the pages that produce them do not exist
 * yet.
 */

import { expect, test, type Page } from "@playwright/test";

/** Opt the page into the MSW worker before any app code runs. */
async function enableMocking(page: Page) {
  await page.addInitScript(() => {
    window.localStorage.setItem("job-agent.msw", "on");
  });
}

/** Steer the MSW handlers into a failure mode. */
async function withScenario(page: Page, scenario: string) {
  await page.setExtraHTTPHeaders({ "x-test-scenario": scenario });
}

test.describe("error paths", () => {
  test("an API 500 renders the error state with its trace id", async ({ page }) => {
    await enableMocking(page);
    await withScenario(page, "readiness-500");
    await page.goto("/jobs");

    const alert = page.getByRole("alert");
    await expect(alert).toBeVisible();
    // The specific reason, not a generic message: the dashboard's
    // summary still renders, because a failed readiness check does not
    // mean the page has nothing to say.
    await expect(alert).toContainText("The API is not healthy");
    await expect(alert).toContainText("The readiness check failed.");
    // The trace id the backend sent, so the user can
    // report it and the team can find the request.
    await expect(alert).toContainText("e2e-trace-readiness-500");
  });

  test("an unreachable API names the network problem", async ({ page }) => {
    await enableMocking(page);
    await withScenario(page, "readiness-network");
    await page.goto("/jobs");

    const alert = page.getByRole("alert");
    await expect(alert).toBeVisible();
    await expect(alert).toContainText("The API is unreachable.");
  });

  test("a malformed (non-JSON) error body is reported specifically", async ({ page }) => {
    await enableMocking(page);
    await withScenario(page, "readiness-malformed");
    await page.goto("/profile");

    const alert = page.getByRole("alert");
    await expect(alert).toBeVisible();
    // A proxy answered with HTML: the client says
    // exactly that, rather than failing to parse.
    await expect(alert).toContainText("The server returned 502 with a non-JSON body.");
  });

  test("a failed settings save surfaces the specific error in the wizard", async ({
    page,
  }) => {
    await enableMocking(page);
    await withScenario(page, "settings-500");
    await page.goto("/settings");

    await expect(page.getByRole("form", { name: "Search preferences" })).toBeVisible();
    await page.getByLabel("Jobs to discover per cycle").fill("80");

    // Saving writes the preferences; the write fails, and the page
    // repeats the reason the backend gave rather than "something went
    // wrong" — and keeps the candidate's edit on screen to retry.
    await page.getByRole("button", { name: "Save preferences" }).click();
    const alert = page.getByRole("alert");
    await expect(alert).toBeVisible();
    await expect(alert).toContainText("Your preferences could not be saved.");
    await expect(alert).toContainText("e2e-trace-settings-500");
    await expect(page.getByLabel("Jobs to discover per cycle")).toHaveValue("80");
    await expect(page.getByRole("button", { name: "Save preferences" })).toBeVisible();
  });

  test("a policy-refused CV upload names the rule", async ({ page }) => {
    await enableMocking(page);
    await withScenario(page, "resume-blocked");
    await page.goto("/onboarding/1");

    await page.setInputFiles("#cv-file", "e2e/fixtures/cv.pdf");
    const alert = page.getByRole("alert");
    await expect(alert).toBeVisible();
    // The refusal names the rule that refused it.
    await expect(alert).toContainText(
      "The upload was refused by policy (resume.file_type).",
    );
  });
});
