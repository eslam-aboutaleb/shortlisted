/**
 * Visual regression baselines (eng. spec §62).
 *
 * Screenshots of every key page at desktop (1440px) and
 * tablet (834px) widths, compared against the baselines
 * committed in `e2e/baselines/`.
 *
 * The suite runs against MSW (the `job-agent.msw`
 * localStorage switch, see `main.tsx`), so the rendered
 * state is deterministic: the same handlers, the same
 * data, on every machine. The real API is only reached
 * by the SSE stream, which MSW does not intercept and
 * which the backend answers with a stable `connected`
 * frame.
 *
 * Regenerate intentionally with
 * `pnpm test:e2e -- --update-snapshots` and review the
 * diff in the commit; an unexplained baseline change is
 * a defect.
 */

import { expect, test, type Page } from "@playwright/test";

/** Opt the page into the MSW worker before any app code runs. */
async function enableMocking(page: Page) {
  await page.addInitScript(() => {
    window.localStorage.setItem("job-agent.msw", "on");
  });
}

/**
 * The moment the dashboard greets the candidate for.
 *
 * The greeting is deliberately a function of an injectable hour
 * (`greetingFor`) so no test has to assert a range, but `DashboardPage`
 * defaults it to `new Date()`. A screenshot of that default is a baseline
 * that expires: the run that captured it near midnight and the run that
 * checks it after 05:00 render different words, and the suite fails for a
 * reason that has nothing to do with the pixels anyone cares about. This is
 * the same trap `docs/architecture.md` records about a golden file
 * regenerated while the screen was broken - a baseline is only as good as
 * what it pins.
 *
 * 09:00 local, because it is a plausible hour to be at the machine and it
 * is fixed by construction rather than by when the suite happens to run.
 */
const GREETING_MOMENT = new Date(2026, 0, 15, 9, 0, 0);

const PAGES = [
  { path: "/", name: "dashboard" },
  { path: "/jobs", name: "jobs" },
  { path: "/jobs/example-job", name: "job-details" },
  { path: "/applications", name: "applications" },
  { path: "/applications/app-1/review", name: "application-review" },
  { path: "/applications/app-1/browser", name: "application-browser" },
  { path: "/profile", name: "profile" },
  { path: "/resumes", name: "resumes" },
  { path: "/answer-bank", name: "answer-bank" },
  { path: "/settings", name: "settings" },
  { path: "/onboarding/1", name: "onboarding-cv-upload" },
] as const;

const WIDTHS = [
  { name: "desktop", width: 1440, height: 900 },
  { name: "tablet", width: 834, height: 1112 },
] as const;

test.describe("visual baselines", () => {
  for (const page of PAGES) {
    for (const viewport of WIDTHS) {
      test(`${page.name} at ${viewport.name} (${viewport.width}px)`, async ({
        page: browserPage,
      }) => {
        await enableMocking(browserPage);
        // Pin the clock before the app's first script runs, so the greeting
        // the dashboard renders is the one the baseline was captured with.
        await browserPage.clock.install({ time: GREETING_MOMENT });
        await browserPage.setViewportSize({
          width: viewport.width,
          height: viewport.height,
        });
        await browserPage.goto(page.path);
        // The page is code-split: wait for the route's
        // content, never screenshot the loading fallback.
        await expect(browserPage.locator("h1")).toBeVisible();
        await expect(
          browserPage.getByRole("status").filter({ hasText: /^Loading / }),
        ).toHaveCount(0);
        await expect(browserPage).toHaveScreenshot(`${page.name}-${viewport.name}.png`);
      });
    }
  }
});
