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
 * at the component level in `PageStates.test.tsx`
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
  test("an API 500 renders the error state with its trace id", async ({
    page,
  }) => {
    await enableMocking(page);
    await withScenario(page, "readiness-500");
    await page.goto("/");

    const alert = page.getByRole("alert");
    await expect(alert).toBeVisible();
    await expect(alert).toContainText("Something went wrong");
    // The specific reason, not a generic message.
    await expect(alert).toContainText("The readiness check failed.");
    // The trace id the backend sent, so the user can
    // report it and the team can find the request.
    await expect(alert).toContainText("e2e-trace-readiness-500");
  });

  test("an unreachable API names the network problem", async ({
    page,
  }) => {
    await enableMocking(page);
    await withScenario(page, "readiness-network");
    await page.goto("/jobs");

    const alert = page.getByRole("alert");
    await expect(alert).toBeVisible();
    await expect(alert).toContainText("The API is unreachable.");
  });

  test("a malformed (non-JSON) error body is reported specifically", async ({
    page,
  }) => {
    await enableMocking(page);
    await withScenario(page, "readiness-malformed");
    await page.goto("/profile");

    const alert = page.getByRole("alert");
    await expect(alert).toBeVisible();
    // A proxy answered with HTML: the client says
    // exactly that, rather than failing to parse.
    await expect(alert).toContainText(
      "The server returned 502 with a non-JSON body.",
    );
  });

  test("a failed settings save surfaces the specific error in the wizard", async ({
    page,
  }) => {
    await enableMocking(page);
    await withScenario(page, "settings-500");
    await page.goto("/onboarding/1");

    // Drive the wizard to its last step.
    await page.setInputFiles("#cv-file", "e2e/fixtures/cv.pdf");
    await expect(page.getByTestId("extraction-review")).toBeVisible();
    await page.getByRole("button", { name: "Continue" }).click();
    await page.getByLabel("Target role").fill("Frontend Engineer");
    await page.getByRole("button", { name: "Add role" }).click();
    await page.getByRole("button", { name: "Continue" }).click();
    await page.getByLabel("Location").fill("Cairo");
    await page.getByRole("button", { name: "Add location" }).click();
    await page.getByLabel("Global").check();
    await page.getByRole("button", { name: "Continue" }).click();
    await page.getByLabel("Minimum salary in EGP").fill("40000");
    await page.getByLabel("Minimum salary in USD").fill("20000");
    await page.getByRole("button", { name: "Continue" }).click();

    // Finishing writes the preferences; the write
    // fails, and the wizard says so specifically.
    await page.getByRole("button", { name: "Finish" }).click();
    const alert = page.getByRole("alert");
    await expect(alert).toBeVisible();
    await expect(alert).toContainText(
      "Your preferences could not be saved.",
    );
    // The candidate is still on the wizard: nothing
    // was lost, and they can retry.
    await expect(
      page.getByRole("button", { name: "Finish" }),
    ).toBeVisible();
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
