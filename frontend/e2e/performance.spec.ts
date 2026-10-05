/**
 * Performance budget, asserted at runtime
 * (eng. spec §61).
 *
 * Route-level code splitting is the budget
 * mechanism: the initial load carries only the
 * shell and the current route's page module,
 * and every other page is fetched on demand
 * when the user navigates to it.
 *
 * The build-time side (initial chunk size,
 * chunk count) is asserted by
 * `scripts/check-bundle-budget.mjs`, which
 * `pnpm build` runs.
 *
 * Long-list windowing is not asserted: no list
 * page exists yet (F2 owns the jobs list, and
 * it paginates); windowing is only needed if a
 * list ever exceeds ~100 rows.
 */

import { expect, test } from "@playwright/test";

/** Module URLs the dev server serves per page. */
/**
 * Whether a URL is a page module.
 *
 * Pages moved from `src/pages/` into `features/<feature>/`, so the
 * match is on the file name rather than the directory: the point of
 * this spec is that exactly one page module is fetched on first paint,
 * wherever a page happens to live.
 */
function isPageModule(url: string): boolean {
  // The dev server appends a cache-busting
  // query parameter, so the match is not
  // anchored to the end of the URL.
  return /\/src\/(pages|features\/\w+)\/.*Page\.tsx/.test(url);
}

test.describe("route-level code splitting", () => {
  test("the initial load fetches only the current route's page", async ({ page }) => {
    const modules: string[] = [];
    page.on("response", (response) => {
      if (isPageModule(response.url())) {
        modules.push(response.url());
      }
    });

    await page.goto("/");
    await expect(page.locator("h1")).toBeVisible();

    // The dashboard's own module loads; no other
    // page's module is fetched on first paint.
    const otherPages = modules.filter((url) => !url.includes("DashboardPage"));
    expect(otherPages, `unexpected page modules: ${otherPages.join(", ")}`).toEqual([]);
  });

  test("navigating to a route fetches its page module on demand", async ({ page }) => {
    const modules: string[] = [];
    page.on("response", (response) => {
      if (isPageModule(response.url())) {
        modules.push(response.url());
      }
    });

    await page.goto("/");
    await expect(page.locator("h1")).toBeVisible();
    expect(modules.filter((url) => url.includes("JobsPage"))).toEqual([]);

    await page.getByRole("link", { name: "Jobs", exact: true }).first().click();
    await expect(page.getByRole("heading", { level: 1, name: "Jobs" })).toBeVisible();

    // The jobs page module was fetched because the
    // user navigated to it - not before.
    expect(modules.filter((url) => url.includes("JobsPage")).length).toBeGreaterThan(0);
  });

  test("the wizard is its own chunk, fetched when entered", async ({ page }) => {
    const modules: string[] = [];
    page.on("response", (response) => {
      // The dev server appends a cache-busting
      // query parameter to module URLs.
      if (/OnboardingPage\.tsx/.test(response.url())) {
        modules.push(response.url());
      }
    });

    await page.goto("/");
    await expect(page.locator("h1")).toBeVisible();
    expect(modules).toEqual([]);

    await page.getByRole("link", { name: "Settings", exact: true }).first().click();
    await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();

    // The wizard chunk is still not loaded: it is
    // only fetched when the candidate opens it.
    expect(modules).toEqual([]);

    await page.goto("/onboarding/1");
    await expect(
      page.getByRole("heading", { level: 2, name: "Upload your CV" }),
    ).toBeVisible();
    expect(modules.length).toBeGreaterThan(0);
  });
});
