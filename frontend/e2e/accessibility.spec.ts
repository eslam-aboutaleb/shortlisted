/**
 * Every page of the shell against axe, with the keyboard contract the
 * human-review gate depends on.
 *
 * The suite is the browser's own audit: axe across the whole shell, and
 * then the finger-level contract the review gate breaks first — one
 * heading per page, a language to read it in, one main landmark, an
 * accessible name on every control, a tab order that follows the
 * shipped order, a visible ring on every focus stop, and an agent
 * state that is said in words rather than painted.
 *
 * These pages run against the shared fixture in `src/test/handlers.ts`
 * rather than the developer's Postgres, for the same reason the visual
 * baselines do: the application the shell has to render is `app-1`,
 * and a route that cannot resolve its run shows an error state, not
 * the screen this suite is auditing. The shell itself is still the
 * real one — the nav, the skip link, the landmarks, the focus rings
 * and the palette are the shipped ones.
 */

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

const ROUTES = [
  "/",
  "/jobs",
  "/jobs/example-job",
  "/applications",
  "/applications/app-1/review",
  "/applications/app-1/browser",
  "/profile",
  "/resumes",
  "/answer-bank",
  "/settings",
  "/analytics",
  "/onboarding/1",
  "/onboarding/2",
  "/onboarding/3",
  "/onboarding/4",
  "/onboarding/5",
  "/onboarding/6",
  "/onboarding/7",
  "/onboarding/8",
] as const;

/**
 * The primary navigation, in the order the shell ships it.
 *
 * Pinned here rather than read back off the page: a reordered nav is
 * a decision, and the next stop after "Jobs" is a decision too.
 */
const NAV_ORDER = [
  "Dashboard",
  "Jobs",
  "Automation",
  "Search assistant",
  "Applications",
  "Analytics",
  "Profile",
  "Resumes",
  "Answer Bank",
  "Settings",
  "Connections",
] as const;

/**
 * The run these pages are audited against.
 *
 * Opted in before any app code runs, so the first request of a load
 * is answered by the worker rather than by an API that holds no
 * `app-1`.
 */
async function useFixtureApplication(page: Page): Promise<void> {
  await page.addInitScript(() => {
    window.localStorage.setItem("job-agent.msw", "on");
  });
}

/** Page-level reads that have not landed yet, as the shell announces them. */
function awaitingRender(page: Page) {
  return page.getByRole("status").filter({ hasText: /^Loading / });
}

/**
 * How many rows the review screen's answers table carries: its header
 * row plus the three fields of the shared fixture's plan (first name,
 * years of Python experience, work authorization).
 *
 * Counting the rows is the assertion that the rows arrived: a `<table>`
 * renders before its rows do, and a page read between the two is a
 * reading of an empty grid.
 */
const REVIEW_ANSWER_ROWS = 4;

/* -------------------------------------------------------------------------- */
/* readiness                                                                   */
/* -------------------------------------------------------------------------- */

/**
 * What a route must show before anything is asserted over it.
 *
 * A page renders its heading above its data, so a visible `h1` proves
 * a shell, not a screen. Each readiness here names the route's own
 * data - a count off the summary, a row out of the table, one of the
 * fixture's postings, the review gate's answers - so the checks that
 * follow read the page the candidate reads.
 */
type Ready = (page: Page) => Promise<void>;

/** The shell's own floor: a heading, and no read still in flight. */
const shellReady: Ready = async (page) => {
  await expect(page.locator("h1")).toBeVisible();
  await expect(awaitingRender(page)).toHaveCount(0);
};

/** One card of the summary, and the funnel that follows it. */
const dashboardReady: Ready = async (page) => {
  await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();
  await expect(
    page.getByRole("listitem").filter({ hasText: "New matches" }).first(),
  ).toBeVisible();
  await expect(page.getByRole("table", { name: /Pipeline funnel/i })).toBeVisible();
  await expect(awaitingRender(page)).toHaveCount(0);
};

/** The page's postings, which is the read its loading state names. */
const jobsReady: Ready = async (page) => {
  await expect(page.getByRole("heading", { level: 1, name: "Jobs" })).toBeVisible();
  await expect(
    page.getByRole("listitem").filter({ hasText: "Senior Backend Engineer" }).first(),
  ).toBeVisible();
  await expect(
    page.getByRole("listitem").filter({ hasText: "Platform Engineer" }).first(),
  ).toBeVisible();
  await expect(awaitingRender(page)).toHaveCount(0);
};

/** The posting itself: its title, its company, and its own fit analysis. */
const jobDetailsReady: Ready = async (page) => {
  await expect(
    page.getByRole("heading", { level: 1, name: "Job details" }),
  ).toBeVisible();
  await expect(page.getByText("Senior Backend Engineer").first()).toBeVisible();
  await expect(page.getByText("Example Labs").first()).toBeVisible();
  // The stored analysis, which exists only once the posting itself arrived.
  await expect(page.getByRole("heading", { name: "Why this matches" })).toBeVisible();
  await expect(
    page.getByText(
      "Strength: Strong Python match: 6 years of production Python in the CV.",
    ),
  ).toBeVisible();
  await expect(awaitingRender(page)).toHaveCount(0);
};

/** The run table, one row per application the fixture holds. */
const applicationsReady: Ready = async (page) => {
  await expect(
    page.getByRole("heading", { level: 1, name: "Applications" }),
  ).toBeVisible();
  await expect(page.getByRole("row")).toHaveCount(4);
  await expect(awaitingRender(page)).toHaveCount(0);
};

/**
 * The review gate, which is the screen this suite exists to protect.
 *
 * Its answers are on screen with the value that would be sent, whoever
 * wrote it, and a question nobody has answered stays open rather than
 * looking answered - so the readiness is the gate's own content, not
 * the shell's placeholder title.
 */
const reviewReady: Ready = async (page) => {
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
  await expect(awaitingRender(page)).toHaveCount(0);
};

/**
 * The browser run: where it is, and the control that ends it.
 *
 * The status and the question count come from the run's own record,
 * so a page still waiting on them never reaches the checks below.
 */
const browserReady: Ready = async (page) => {
  await expect(
    page.getByRole("heading", { level: 1, name: "Browser Automation" }),
  ).toBeVisible();
  await expect(page.getByText("Ready for review").first()).toBeVisible();
  await expect(
    page.getByText("The form is filled and waiting for your review"),
  ).toBeVisible();
  await expect(page.getByText(/3 questions on this form/)).toBeVisible();
  await expect(page.getByText("Opened application")).toBeVisible();
  await expect(page.getByRole("textbox", { name: /what happened/i })).toBeVisible();
  await expect(
    page.getByRole("button", { name: /mark as failed/i }).first(),
  ).toBeVisible();
  await expect(awaitingRender(page)).toHaveCount(0);
};

/** The profile's own details, not the shell's placeholders. */
const profileReady: Ready = async (page) => {
  await expect(page.getByRole("heading", { level: 1, name: "Profile" })).toBeVisible();
  await expect(page.getByRole("region", { name: "Your details" })).toBeVisible();
  await expect(page.getByText("Eslam Aboutaleb").first()).toBeVisible();
  await expect(awaitingRender(page)).toHaveCount(0);
};

/** The bank's own answer to an endpoint that is declared but not written. */
const answerBankReady: Ready = async (page) => {
  await expect(
    page.getByRole("heading", { level: 1, name: "Answer Bank" }),
  ).toBeVisible();
  await expect(page.getByText("No saved answers yet").first()).toBeVisible();
  await expect(awaitingRender(page)).toHaveCount(0);
};

/** The preferences form, which is the page's own content. */
const settingsReady: Ready = async (page) => {
  await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
  await expect(
    page.getByRole("button", { name: /save preferences/i }).first(),
  ).toBeVisible();
  await expect(awaitingRender(page)).toHaveCount(0);
};

/** The outcome counts, one per outcome the analytics read counts. */
const analyticsReady: Ready = async (page) => {
  await expect(page.getByRole("heading", { level: 1, name: "Analytics" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Application outcomes" })).toBeVisible();
  await expect(
    page.getByRole("listitem").filter({ hasText: "Applications" }).first(),
  ).toBeVisible();
  await expect(awaitingRender(page)).toHaveCount(0);
};

/** A wizard step: its own question, inside the progress it belongs to. */
const onboardingReady =
  (question: RegExp): Ready =>
  async (page) => {
    await expect(
      page.getByRole("heading", { level: 1, name: "Onboarding" }),
    ).toBeVisible();
    await expect(
      page.getByRole("navigation", { name: "Onboarding progress" }),
    ).toBeVisible();
    await expect(page.getByRole("heading", { name: question })).toBeVisible();
    await expect(awaitingRender(page)).toHaveCount(0);
  };

/** Every route and the proof this suite needs before it reads the page. */
const READY: readonly { readonly path: string; readonly ready: Ready }[] = [
  { path: "/", ready: dashboardReady },
  { path: "/jobs", ready: jobsReady },
  { path: "/jobs/example-job", ready: jobDetailsReady },
  { path: "/applications", ready: applicationsReady },
  { path: "/applications/app-1/review", ready: reviewReady },
  { path: "/applications/app-1/browser", ready: browserReady },
  { path: "/profile", ready: profileReady },
  { path: "/resumes", ready: shellReady },
  { path: "/answer-bank", ready: answerBankReady },
  { path: "/settings", ready: settingsReady },
  { path: "/analytics", ready: analyticsReady },
  { path: "/onboarding/1", ready: onboardingReady(/Upload your CV/i) },
  { path: "/onboarding/2", ready: onboardingReady(/What roles are you targeting/i) },
  { path: "/onboarding/3", ready: onboardingReady(/Where will you work/i) },
  { path: "/onboarding/4", ready: onboardingReady(/salary expectations/i) },
  { path: "/onboarding/5", ready: onboardingReady(/applications per cycle/i) },
  { path: "/onboarding/6", ready: onboardingReady(/companies to exclude/i) },
  { path: "/onboarding/7", ready: onboardingReady(/Any filters to add/i) },
  { path: "/onboarding/8", ready: onboardingReady(/Review your preferences/i) },
];

function readyFor(path: string): Ready {
  const route = READY.find((candidate) => candidate.path === path);
  if (!route) throw new Error(`No readiness defined for ${path}.`);
  return route.ready;
}

test.beforeEach(async ({ page }) => {
  await useFixtureApplication(page);
});

/* -------------------------------------------------------------------------- */
/* axe                                                                         */
/* -------------------------------------------------------------------------- */

test.describe("accessibility", () => {
  test("each page has one main landmark", async ({ page }) => {
    // Nineteen navigations of the whole app: the budget is for the
    // machine's lap, not for a page's.
    test.setTimeout(120_000);
    for (const path of ROUTES) {
      await page.goto(path);
      await readyFor(path)(page);
      await expect(page.getByRole("main")).toHaveCount(1);
    }
  });

  test("every page has exactly one h1", async ({ page }) => {
    // Nineteen navigations of the whole app: the budget is for the
    // machine's lap, not for a page's.
    test.setTimeout(120_000);
    for (const path of ROUTES) {
      await page.goto(path);
      await readyFor(path)(page);
      const headings = page.getByRole("heading", { level: 1 });
      await expect(headings).toHaveCount(1);
    }
  });

  test("document declares a language", async ({ page }) => {
    // Nineteen navigations of the whole app: the budget is for the
    // machine's lap, not for a page's.
    test.setTimeout(120_000);
    for (const path of ROUTES) {
      await page.goto(path);
      await readyFor(path)(page);
      await expect(page.locator("html")).toHaveAttribute("lang", /[a-z]{2}/);
    }
  });

  // 19 routes * axe's full rule set is the suite's floor. Fix every
  // violation it names unless the rule is not applicable, which
  // none of these pages claim.
  for (const path of ROUTES) {
    test(`${path} has no detectable a11y violations`, async ({ page }) => {
      await page.goto(path);
      await readyFor(path)(page);

      const results = await new AxeBuilder({ page })
        .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
        .analyze();

      expect(results.violations).toEqual([]);
    });
  }

  test("interactive controls have accessible names", async ({ page }) => {
    // Nineteen navigations and a read of every control: the budget is
    // for the machine's lap, not for a page's.
    test.setTimeout(120_000);

    for (const path of ROUTES) {
      await page.goto(path);
      await readyFor(path)(page);

      // One pass over the page rather than a round trip per control:
      // the assertion is unchanged, the reading of it is one evaluate.
      const unnamed = await page.evaluate(() => {
        const named = (el: Element): boolean => {
          const labelled = el.getAttribute("aria-labelledby");
          if (labelled) {
            const text = labelled
              .split(/\s+/)
              .map((id) => document.getElementById(id)?.textContent ?? "")
              .join(" ")
              .trim();
            if (text) return true;
          }
          const aria = el.getAttribute("aria-label")?.trim();
          if (aria) return true;
          if (el.id) {
            const label = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
            if (label?.textContent?.trim()) return true;
          }
          const wrapped = el.closest("label");
          if (wrapped?.textContent?.trim()) return true;
          // The floor is deliberately stricter than the spec's name
          // computation: a `title` or a `placeholder` does satisfy an
          // accessible name, and axe accepts it, but neither is a label
          // a candidate reads. Text, association and aria are.
          return (el.textContent?.trim() ?? "").length > 0;
        };

        return Array.from(
          document.querySelectorAll(
            'button, a[href], summary, input:not([type="hidden"]), textarea, select, [role="button"], [role="link"], [role="checkbox"], [role="radio"], [role="tab"], [role="combobox"], [role="textbox"]',
          ),
        )
          .filter((el) => {
            const rect = el.getBoundingClientRect();
            // A control no candidate can reach is not a control: an
            // element removed from assistive technology and from the
            // tab order is the widget's own implementation, the way a
            // switch keeps its state in a hidden checkbox. What is
            // asserted is what a keyboard and a screen reader meet.
            if (el.closest('[aria-hidden="true"]')) return false;
            const tabindex = el.getAttribute("tabindex");
            if (tabindex !== null && Number(tabindex) < 0) return false;
            return rect.width > 0 && rect.height > 0;
          })
          .filter((el) => !named(el))
          .map((el) => el.outerHTML.slice(0, 200));
      });

      expect(unnamed, `${path} carries a control with no accessible name`).toEqual([]);
    }
  });

  test("tab order: skip link, primary nav in order, then page actions", async ({
    page,
  }) => {
    await page.goto("/");
    await dashboardReady(page);

    // The skip link comes first: reaching it is one press from a reload.
    await page.keyboard.press("Tab");
    await expect(page.getByRole("link", { name: /skip to main content/i })).toBeFocused();

    // Then the primary nav, in the order the shell declares it.
    for (const item of NAV_ORDER) {
      await page.keyboard.press("Tab");
      await expect(page.getByRole("link", { name: item, exact: true })).toBeFocused();
    }

    // On the dashboard, the setup entry follows the primary nav before focus leaves the sidebar.
    await page.keyboard.press("Tab");
    await expect(
      page.getByRole("link", { name: /finish setting up|edit search setup/i }),
    ).toBeFocused();

    // Then the header's action: where the settings live.
    await page.keyboard.press("Tab");
    await expect(page.getByRole("link", { name: /search settings/i })).toBeFocused();

    // If the first-run panel is visible on the dashboard, it sits above the search box.
    const firstRun = page.getByRole("region", { name: /finish setting up your search/i });
    if (await firstRun.isVisible()) {
      const panelLinks = firstRun.getByRole("link");
      const count = await panelLinks.count();
      for (let i = 0; i < count; i++) {
        await page.keyboard.press("Tab");
        await expect(panelLinks.nth(i)).toBeFocused();
      }
    }

    // Then the page's own action, not before it. The dashboard's search
    // is a box before it is a button, so the box is reached first and the
    // button beside it is the action that submits it - a stop order that
    // reads the box, then acts on what it holds.
    await page.keyboard.press("Tab");
    await expect(
      page.getByRole("searchbox", { name: /describe the job/i }),
    ).toBeFocused();

    await page.keyboard.press("Tab");
    await expect(page.getByRole("button", { name: /search jobs/i })).toBeFocused();
  });

  /**
   * One tab through a route, and the ring on every stop of it.
   *
   * The walk is a real keyboard walk: what is read is the ring the
   * browser paints for the element it just moved to, which is the only
   * ring a candidate ever sees.
   */
  async function expectFocusRingOnEveryStop(page: Page, path: string): Promise<void> {
    const focusableCount = await page.evaluate(() => {
      const nodes = document.querySelectorAll(
        'a[href], button:not([disabled]), input:not([type="hidden"]):not([disabled]), textarea:not([disabled]), select:not([disabled]), summary, [tabindex]:not([tabindex="-1"])',
      );
      // What a keyboard meets, not what the DOM holds: a composite's
      // hidden native control is aria-hidden and no tab stop; an item
      // of a roving-tabindex composite (a radio the arrows reach) is
      // tabindex="-1" and no tab stop either - its group root is the
      // one stop the group costs. Counting any of them tabs past the
      // last real stop and reports the document body as a control
      // with no ring.
      return Array.from(nodes).filter((el) => {
        if (el.getAttribute("aria-hidden") === "true") return false;
        if (el.closest('[aria-hidden="true"]')) return false;
        const tabIndex = el.getAttribute("tabindex");
        if (tabIndex !== null && Number(tabIndex) < 0) return false;
        if (el.getClientRects().length === 0) return false;
        if (el instanceof HTMLInputElement && el.type === "radio") {
          const group = Array.from(
            document.querySelectorAll<HTMLInputElement>(
              `input[type="radio"][name="${CSS.escape(el.name)}"]`,
            ),
          );
          const checked = group.find((radio) => radio.checked);
          return checked ? el === checked : el === group[0];
        }
        return true;
      }).length;
    });

    expect(focusableCount, `focusable controls on ${path}`).toBeGreaterThan(0);

    // Cap the walk: a runaway loop here is a hang, and every page in
    // this suite settles far below it.
    const tabs = Math.min(focusableCount, 90);
    for (let i = 0; i < tabs; i += 1) {
      await page.keyboard.press("Tab");
      const focused = await page.evaluate(() => {
        const el = document.activeElement;
        if (!el || el === document.body) return null;
        const style = getComputedStyle(el);
        return { outlineStyle: style.outlineStyle, outlineWidth: style.outlineWidth };
      });

      // A stop that focused nothing is focus leaving the page, which
      // is the failure this walk exists to report; stepping over it
      // would let a page whose tab order runs off the end pass.
      if (!focused) {
        throw new Error(`${path} focused nothing at tab stop ${i + 1}`);
      }

      expect(
        focused.outlineStyle,
        `${path} focused an element with no visible focus ring (style: ${focused.outlineStyle}, width: ${focused.outlineWidth}) at tab stop ${i + 1}`,
      ).not.toBe("none");

      expect(
        focused.outlineWidth,
        `${path} focused an element whose focus ring has no width (${focused.outlineWidth}) at tab stop ${i + 1}`,
      ).not.toBe("0px");
    }
  }

  // One test per route rather than one sweep over the shell: the walk is
  // a real keyboard walk, so a single test over 19 routes is minutes of
  // tab presses that a loaded machine kills midway. Every route is
  // covered either way, and a route is now reported on its own.
  for (const path of ROUTES) {
    test(`${path} shows a visible focus ring on every keyboard-reachable control`, async ({
      page,
    }) => {
      await page.goto(path);
      await readyFor(path)(page);
      await expectFocusRingOnEveryStop(page, path);
    });
  }

  test("agent status is conveyed by text and shape, never colour alone", async ({
    page,
  }) => {
    await page.goto("/");
    await dashboardReady(page);

    const status = page.locator('p[aria-live="polite"]').filter({ hasText: "Agent:" });
    await expect(status).toBeVisible();

    // The state is written out, not only tinted.
    await expect(status).toHaveText(/Agent:\s*(Idle|Running|Needs your input|Paused)/);

    // A second cue rides along, so the state survives colour blindness
    // and a monochrome print.
    const glyph = status.locator('span[aria-hidden="true"]');
    await expect(glyph).toBeVisible();
    await expect(glyph).toHaveText(/[○◐▲❙]/);
  });
});
