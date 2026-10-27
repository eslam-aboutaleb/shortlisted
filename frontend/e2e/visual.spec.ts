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
 * Each page names the thing that proves its own data is on
 * screen (`ready` below). Waiting for the absence of a
 * status line only proves the shell rendered, which is not
 * the same claim: the page header renders above the data
 * by design, so a screenshot taken at that instant is a
 * picture of a frame rather than of a screen. That wait is
 * how the review screen came to be recorded without the
 * Skip / Retry / Submit controls of the human-review gate
 * anywhere in the picture.
 *
 * Regenerate intentionally with
 * `pnpm test:e2e -- --update-snapshots` and review the
 * diff in the commit; an unexplained baseline change is
 * a defect. The snapshot template writes into
 * `e2e/baselines/`, inside the repo, so `git status` names
 * every regenerated file - a diff that shows nothing
 * changed means nothing changed.
 */

import { expect, test, type Page } from "@playwright/test";
import { fileURLToPath } from "node:url";
import { readFile } from "node:fs/promises";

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
const GREETING_MOMENT = new Date("2026-01-15T09:00:00Z");

/** What a page must show before its screenshot is taken. */
type Readiness = (page: Page) => Promise<void>;

/** A page a baseline is recorded for, and what it must show first. */
interface BaselinePage {
  readonly path: string;
  readonly name: string;
  /** What must be on screen before the shutter. Defaults to the shell. */
  readonly ready?: Readiness;
  /** A capture of the whole page rather than of the viewport. */
  readonly fullPage?: boolean;
}

/**
 * The shell, for a page whose first paint is already its content.
 *
 * The heading is rendered above the data by design, so the page's own
 * loading state is the only thing left to wait for - and it is named
 * ("Loading jobs...", "Loading the application..."), which a
 * route-level Suspense fallback labelled "Loading" can never satisfy.
 */
const shellReady: Readiness = async (page) => {
  await expect(page.locator("h1")).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: /^Loading / })).toHaveCount(0);
};

/**
 * How many rows the review screen's answers table carries: its header
 * row plus the three fields of the shared MSW fixture's plan
 * (`src/test/handlers.ts` - first name, years of Python experience, work
 * authorization).
 *
 * Counting the rows is the assertion that the rows arrived: a `<table>`
 * renders before its rows do, and a screenshot taken between the two is
 * a picture of an empty grid.
 */
const REVIEW_ANSWER_ROWS = 4;

/**
 * The review screen's own data: the job the application targets, the
 * answers that would be sent, and the controls that move the application
 * on.
 *
 * Three assertions, because that is what the screen is made of and
 * because the shell renders before any of it:
 *
 *  1. the job's title and company, which exist only once
 *     `GET /api/jobs/:id` has been answered - the header's title is the
 *     placeholder "Application review" until then, so an `h1` alone
 *     says nothing about this job;
 *  2. the answers, row by row, with the value that would be sent. The
 *     fixture deliberately carries one field grounded in the CV and one
 *     that only the candidate may answer, so both an answer and a
 *     "No answer yet" must be on screen;
 *  3. the action controls - Skip, Retry and the Submit the whole
 *     human-review gate hangs on. They render in the same aside as the
 *     readiness checklist, so finding them proves the actions arrived
 *     and not only their description.
 */
const reviewReady: Readiness = async (page) => {
  await expect(
    page.getByRole("heading", { level: 1, name: "Senior Backend Engineer" }),
  ).toBeVisible();
  const job = page.getByRole("region", { name: "Job" });
  await expect(job.getByText("Senior Backend Engineer", { exact: true })).toBeVisible();
  await expect(job.getByText("Example Labs", { exact: true })).toBeVisible();

  const answers = page.getByRole("table", { name: "Application fields" });
  await expect(answers.getByRole("row")).toHaveCount(REVIEW_ANSWER_ROWS);
  await expect(answers.getByText("Eslam", { exact: true })).toBeVisible();
  await expect(answers.getByText("No answer yet", { exact: true })).toBeVisible();

  for (const control of [
    "Save draft",
    "Skip this application",
    "Retry this application",
    "Submit application",
  ]) {
    await expect(page.getByRole("button", { name: control, exact: true })).toBeVisible();
  }
};

/**
 * The resume list's own content.
 *
 * The wait is for the card the fixture holds, not for the shell: with
 * only the shell's wait the shutter can fire while the list is still
 * its loading skeleton, and the baseline records a frame rather than
 * a screen. That is how the resumes baselines came to pin a skeleton
 * while the page itself was one read away from its content.
 */
const resumesReady: Readiness = async (page) => {
  await expect(
    page.getByText("Eslam_CV_AI_Fullstack_GenAI-2.docx.pdf").first(),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "View rendered PDF" }).first(),
  ).toBeVisible();
};

/**
 * Every page a baseline is recorded for, and what each one must show
 * first.
 *
 * The annotation is the guard, as the `as const` was before it: an object
 * literal carrying a key no page has fails the build, so a page cannot
 * drift out of the set by being typo'd into it. `ready` and `fullPage`
 * are optional so a page states only what is true of it.
 */
const PAGES: readonly BaselinePage[] = [
  { path: "/", name: "dashboard" },
  { path: "/jobs", name: "jobs" },
  { path: "/jobs/example-job", name: "job-details" },
  { path: "/applications", name: "applications" },
  {
    path: "/applications/app-1/review",
    name: "application-review",
    ready: reviewReady,
    // The whole screen rather than the viewport: the review page is
    // taller than either recorded viewport, and its Skip / Retry /
    // Submit controls sit under the fold of both. A frame capture
    // leaves the load-bearing controls of the human-review gate
    // outside the baseline, which is exactly the coverage this suite
    // is here to hold.
    fullPage: true,
  },
  { path: "/applications/app-1/browser", name: "application-browser" },
  { path: "/profile", name: "profile" },
  { path: "/resumes", name: "resumes", ready: resumesReady },
  { path: "/answer-bank", name: "answer-bank" },
  { path: "/settings", name: "settings" },
  { path: "/onboarding/1", name: "onboarding-cv-upload" },
];

const WIDTHS = [
  { name: "mobile", width: 375, height: 812 },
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
        await (page.ready ?? shellReady)(browserPage);
        await browserPage.evaluate(() => document.fonts.ready);
        await expect(browserPage).toHaveScreenshot(`${page.name}-${viewport.name}.png`, {
          fullPage: page.fullPage ?? false,
          // The test harness marker has its own browser/screenshot coverage;
          // product baselines compare the UI that production users receive.
          stylePath: fileURLToPath(
            new URL("./fixtures/product-screenshot.css", import.meta.url),
          ),
        });
      });
    }
  }
});

// A controlled style regression must fail comparison without rewriting evidence.
test("visual comparison rejects deliberate drift and preserves its baseline", async ({
  page,
}, testInfo) => {
  expect(
    ["all", "changed"],
    "Run the deliberate-drift check in comparison mode. Regenerate pages with -g 'visual baselines'.",
  ).not.toContain(testInfo.config.updateSnapshots);
  await enableMocking(page);
  await page.clock.install({ time: GREETING_MOMENT });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/");
  await shellReady(page);
  await page.evaluate(() => document.fonts.ready);
  const path = testInfo.snapshotPath("dashboard-desktop.png");
  const before = await readFile(path);
  await page.addStyleTag({ content: "body { filter: invert(1) !important; }" });
  let rejected = false;
  try {
    await expect(page).toHaveScreenshot("dashboard-desktop.png", {
      timeout: 700,
      stylePath: fileURLToPath(
        new URL("./fixtures/product-screenshot.css", import.meta.url),
      ),
    });
  } catch (error) {
    rejected = /Screenshot comparison failed|pixels.*different|Expected.*image/s.test(
      String(error),
    );
  }
  expect(rejected).toBe(true);
  expect(await readFile(path)).toEqual(before);
});
