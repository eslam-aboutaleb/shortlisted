/**
 * Activation (plan 41, workstream A).
 *
 * The two things a first-run candidate had to be told about: the setup
 * they have left, and where the destinations are. Before this, onboarding
 * was eight steps behind a link nobody sent, Analytics was a route with no
 * way to reach it, and the dashboard counted work the candidate had
 * nothing to click on.
 *
 * The journey runs on the shared fixtures in `src/test/handlers.ts`,
 * opt-in through the same `job-agent.msw` flag the accessibility and
 * visual suites use. The dev database holds one finished candidate, so an
 * API-backed run would answer "setup is done" and prove nothing about the
 * first run; the fixture holds a candidate who has uploaded a CV but never
 * named a role, which is the state the panel exists for.
 */

import { expect, test, type Page } from "@playwright/test";

/** Serve the shared fixtures rather than the developer's Postgres. */
async function useFixtures(page: Page) {
  await page.addInitScript(() => {
    window.localStorage.setItem("job-agent.msw", "on");
  });
}

/** The dashboard's first-run panel. */
const firstRunPanel = (page: Page) =>
  page.getByRole("region", { name: /finish setting up your search/i });

test.describe("activation", () => {
  test("a first-run candidate is told what setup is left and reaches it", async ({
    page,
  }) => {
    await useFixtures(page);
    await page.goto("/");
    await expect(
      page.getByRole("heading", { level: 1, name: "Dashboard" }),
    ).toBeVisible();

    const panel = firstRunPanel(page);
    await expect(panel).toBeVisible();
    // The fixture has a CV and no role, so the step that is left is named,
    // at the wizard step that answers it.
    await expect(
      panel.getByRole("link", { name: "Step 2: Target roles" }),
    ).toHaveAttribute("href", "/onboarding/2");

    // The panel's own action is the wizard's entry, which is where a
    // candidate with nothing uploaded at all is sent: step 1.
    await panel.getByRole("link", { name: /start with step 1/i }).click();
    await expect(page).toHaveURL(/\/onboarding\/1$/);
    await expect(
      page.getByRole("heading", { level: 1, name: "Onboarding" }),
    ).toBeVisible();
    await expect(page.getByRole("region", { name: /upload your cv/i })).toBeVisible();
  });

  test("the first-run panel is an offer, not a gate", async ({ page }) => {
    await useFixtures(page);
    await page.goto("/");
    await expect(firstRunPanel(page)).toBeVisible();

    // The search box is where it was, and it is still usable: a candidate
    // who wants to search before setup is finished searches anyway.
    const box = page.getByRole("searchbox", { name: /describe the job/i });
    await expect(box).toBeVisible();
    await expect(page.getByRole("button", { name: /search jobs/i })).toBeEnabled();

    // Typing and searching works while the panel is still up.
    await box.fill("platform engineer");
    await page.getByRole("button", { name: /search jobs/i }).click();
    await expect(
      page
        .getByRole("region", { name: /search activity/i })
        .or(page.getByText(/no searches yet/i)),
    ).toBeVisible();
    // The panel does not move, and nothing about the search is blocked.
    await expect(firstRunPanel(page)).toBeVisible();
  });

  test("Analytics is reachable from the primary navigation", async ({ page }) => {
    await useFixtures(page);
    await page.goto("/");
    await expect(
      page.getByRole("heading", { level: 1, name: "Dashboard" }),
    ).toBeVisible();

    const nav = page.getByRole("navigation", { name: "Primary", exact: true });
    const analytics = nav.getByRole("link", { name: "Analytics" });
    await expect(analytics).toBeVisible();
    await expect(analytics).toHaveAttribute("href", "/analytics");

    // It is a destination, not a label: activating it lands there.
    await analytics.click();
    await expect(
      page.getByRole("heading", { level: 1, name: "Analytics" }),
    ).toBeVisible();
    await expect(nav.getByRole("link", { name: "Analytics" })).toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  test("onboarding is a setup action, not a work-queue item", async ({ page }) => {
    await useFixtures(page);
    await page.goto("/");
    await expect(
      page.getByRole("heading", { level: 1, name: "Dashboard" }),
    ).toBeVisible();

    // Its own group, after the destinations, named by what it does.
    const setup = page.getByRole("navigation", { name: "Setup", exact: true });
    await expect(setup).toBeVisible();
    // The fixture has uploaded a CV but named no role, so setup is
    // unfinished and the entry says so, opening the wizard's first step.
    await expect(setup.getByRole("link", { name: "Finish setting up" })).toHaveAttribute(
      "href",
      "/onboarding/1",
    );

    // Settings stays in the primary nav's Preferences group, and is not this.
    const primary = page.getByRole("navigation", { name: "Primary", exact: true });
    await expect(
      primary.getByRole("link", { name: "Settings", exact: true }),
    ).toHaveAttribute("href", "/settings");
  });

  test("the dashboard says what needs the candidate's attention", async ({ page }) => {
    await useFixtures(page);
    await page.goto("/");
    await expect(
      page.getByRole("heading", { level: 1, name: "Dashboard" }),
    ).toBeVisible();

    const area = page.getByRole("region", { name: /what needs your attention/i });
    await expect(area).toBeVisible();
    // The fixture leaves one application ready for review, and counts it
    // from the summary rather than from anything the page guessed.
    await expect(area.getByText(/1 application ready to apply/i)).toBeVisible();
    await expect(area.getByText("Counts: READY_FOR_REVIEW")).toBeVisible();
    // Both rows are deep links into the work itself.
    await expect(
      area.getByRole("link", { name: /applications/i }).first(),
    ).toHaveAttribute("href", "/applications");

    await area.getByRole("link", { name: /review applications/i }).click();
    await expect(
      page.getByRole("heading", { level: 1, name: "Applications" }),
    ).toBeVisible();
  });
});
