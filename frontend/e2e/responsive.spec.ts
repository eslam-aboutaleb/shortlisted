/**
 * Responsive behaviour (spec §77).
 *
 * Desktop is the primary experience: the sidebar carries the
 * navigation. Below the `md` breakpoint the sidebar yields to the
 * compact navigation panel the header's Menu control opens — one
 * navigation landmark per breakpoint, both named "Primary" — and that
 * panel must be fully keyboard- and screen-reader-usable. Every page
 * must render without horizontal overflow.
 *
 * The browser automation view may remain desktop-focused, but it must
 * degrade gracefully: a clear message, never a broken layout.
 *
 * Review/approve/reject and answer editing are the F4
 * application-review features; those interactions are skipped until
 * that phase lands (the routes exist as placeholders today).
 */

import { expect, test, type Page } from "@playwright/test";

/**
 * Every destination the shell renders as navigation, in the order
 * `NAV_ITEMS` renders them: the product's seven destinations plus the
 * search-assistant route the shell carries alongside them.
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

const WIDTHS = [
  { name: "desktop", width: 1440, height: 900 },
  { name: "tablet", width: 834, height: 1112 },
  { name: "narrow", width: 700, height: 800 },
  { name: "mobile", width: 375, height: 667 },
] as const;

const PAGES = [
  "/",
  "/jobs",
  "/assistant",
  "/applications",
  "/profile",
  "/resumes",
  "/answer-bank",
  "/settings",
  "/analytics",
] as const;

/**
 * The compact navigation panel the header's Menu control opens below
 * `md`.
 *
 * Both navigation landmarks are named "Primary": the sidebar is
 * `display:none` below `md`, so in a narrow viewport a role query
 * resolves to this panel and to nothing else. The `#id` is the one the
 * header button's `aria-controls` names, so a rename in the component
 * breaks this locator instead of quietly matching the sidebar.
 */
const compactNav = (page: Page) => page.locator("#mobile-primary-navigation");

/** Open the compact panel the way a pointer or a tap does. */
async function openCompactNav(page: Page) {
  await page.getByRole("button", { name: "Menu", exact: true }).click();
  await expect(compactNav(page)).toBeVisible();
}

test.describe("layout breakpoints", () => {
  // The shell switches at Tailwind's `md` breakpoint (768px): from
  // there up the sidebar carries the navigation; below it the compact
  // panel takes over, and it is collapsed until the header's Menu
  // control opens it. A tablet (834px) keeps the sidebar.
  test("desktop shows the sidebar and hides the compact panel", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/");
    await expect(page.locator("h1")).toBeVisible();
    await expect(
      page.getByRole("navigation", { name: "Primary", exact: true }),
    ).toBeVisible();
    // Both landmarks are in the document at every width; only the one
    // for this breakpoint is shown.
    await expect(compactNav(page)).toBeHidden();
  });

  test("tablet (834px) keeps the sidebar", async ({ page }) => {
    await page.setViewportSize({ width: 834, height: 1112 });
    await page.goto("/");
    await expect(page.locator("h1")).toBeVisible();
    await expect(
      page.getByRole("navigation", { name: "Primary", exact: true }),
    ).toBeVisible();
    await expect(compactNav(page)).toBeHidden();
  });

  for (const viewport of WIDTHS.slice(2)) {
    test(`${viewport.name} (${viewport.width}px) moves navigation to the compact panel`, async ({
      page,
    }) => {
      await page.setViewportSize({
        width: viewport.width,
        height: viewport.height,
      });
      await page.goto("/");
      await expect(page.locator("h1")).toBeVisible();
      // The sidebar is display:none below md; the compact panel takes
      // over. Both landmarks exist, only one shows.
      await expect(
        page.getByRole("navigation", { name: "Primary", exact: true }),
      ).toBeHidden();
      // The panel is collapsed behind the header's Menu control rather
      // than being a permanent bar, so it is hidden until that control
      // opens it.
      await expect(compactNav(page)).toBeHidden();
      await openCompactNav(page);
      for (const label of NAV_ORDER) {
        await expect(compactNav(page).getByRole("link", { name: label })).toBeVisible();
      }
    });
  }
});

test.describe("compact navigation", () => {
  test.use({ viewport: { width: 375, height: 667 } });

  test("is keyboard-navigable in nav order", async ({ page }) => {
    await page.goto("/");
    await expect(page.locator("h1")).toBeVisible();

    // The panel is closed until the header's Menu control opens it,
    // and a keyboard user opens it the same way: reach the control,
    // activate it with the keyboard.
    await page.getByRole("button", { name: "Menu", exact: true }).focus();
    await page.keyboard.press("Enter");
    await expect(compactNav(page)).toBeVisible();

    // Tab on, collecting each stop. The panel's own links are one
    // contiguous run of tab stops in the order the shell renders them,
    // so the walk stops as soon as focus leaves the panel.
    const focused: string[] = [];
    let leftPanel = false;
    for (let i = 0; i < NAV_ORDER.length + 2; i++) {
      await page.keyboard.press("Tab");
      const stop = await page.evaluate(() => {
        const el = document.activeElement as HTMLElement | null;
        if (!el || el === document.body) return null;
        return {
          name: el.getAttribute("aria-label") ?? el.textContent?.trim() ?? "",
          inPanel: el.closest("#mobile-primary-navigation") !== null,
        };
      });
      if (stop === null) break;
      if (!stop.inPanel && leftPanel) break;
      if (stop.inPanel) {
        leftPanel = true;
        focused.push(stop.name);
      }
    }
    expect(focused).toEqual([...NAV_ORDER]);
  });

  test("marks the active route with aria-current", async ({ page }) => {
    await page.goto("/jobs");
    await expect(page.locator("h1")).toBeVisible();
    await openCompactNav(page);
    await expect(compactNav(page).getByRole("link", { name: "Jobs" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    for (const label of NAV_ORDER) {
      if (label === "Jobs") continue;
      await expect(
        compactNav(page).getByRole("link", { name: label }),
      ).not.toHaveAttribute("aria-current");
    }
  });

  test("navigates to a route when an item is activated", async ({ page }) => {
    await page.goto("/");
    await expect(page.locator("h1")).toBeVisible();
    await openCompactNav(page);
    await compactNav(page).getByRole("link", { name: "Settings" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
  });

  test("a touch control reports the state it changes", async ({ page }) => {
    await page.goto("/");
    await expect(page.locator("h1")).toBeVisible();
    // The panel's opener is the header's touch control below `md`. The
    // state it changes is on the control itself — `aria-expanded`, the
    // name that flips with it, and `aria-controls` naming the region it
    // opens — never a layout change alone.
    const toggle = page.getByRole("button", { name: "Menu", exact: true });
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await expect(toggle).toHaveAttribute("aria-controls", "mobile-primary-navigation");
    await expect(compactNav(page)).toBeHidden();

    await toggle.click();

    const opened = page.getByRole("button", { name: "Close menu", exact: true });
    await expect(opened).toHaveAttribute("aria-expanded", "true");
    await expect(opened).toHaveAttribute("aria-controls", "mobile-primary-navigation");
    await expect(compactNav(page)).toBeVisible();

    // The state is announced, not merely visual: the header carries the
    // agent's state in a polite live region, as text and a shape.
    await expect(page.locator('header p[aria-live="polite"]')).toHaveText(
      /Agent:\s*(Idle|Running|Needs your input|Paused)/,
    );
  });

  test("views the applications list", async ({ page }) => {
    await page.goto("/applications");
    await expect(
      page.getByRole("heading", { level: 1, name: "Applications" }),
    ).toBeVisible();
    await expect(page.getByText(/no applications/i)).toBeVisible();
  });
});

test.describe("graceful degradation", () => {
  test.use({ viewport: { width: 375, height: 667 } });

  test("the browser automation view shows a clear message, not a broken layout", async ({
    page,
  }) => {
    await page.goto("/applications/app-1/browser");
    await expect(
      page.getByRole("heading", { level: 1, name: "Browser Automation" }),
    ).toBeVisible();
    // The desktop-focused view degrades to an explicit message.
    await expect(page.getByText(/desktop-focused/i)).toBeVisible();
    // No horizontal overflow: the layout is intact.
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - window.innerWidth,
    );
    expect(overflow).toBeLessThanOrEqual(0);
  });

  test("no page overflows horizontally at any width", async ({ page }) => {
    for (const viewport of WIDTHS) {
      await page.setViewportSize({
        width: viewport.width,
        height: viewport.height,
      });
      for (const path of PAGES) {
        await page.goto(path);
        await expect(page.locator("h1")).toBeVisible();
        const overflow = await page.evaluate(
          () => document.documentElement.scrollWidth - window.innerWidth,
        );
        expect(
          overflow,
          `horizontal overflow on ${path} at ${viewport.name}`,
        ).toBeLessThanOrEqual(0);
      }
    }
  });
});

test.describe("the application review", () => {
  const reviewAnswers = (page: Page) =>
    page.getByRole("table", { name: "Application fields" }).locator("tbody tr");

  /**
   * Serve the review gate from the shared fixtures.
   *
   * This suite otherwise runs against the real API, which holds no
   * `app-1` on a fresh database: the route then answers with an error
   * state rather than the screen this test is about, and the submit
   * control is never rendered. Opting in is a navigation-scoped
   * choice, so it is made for this route alone rather than for every
   * page the suite visits.
   */
  async function useFixtures(page: Page): Promise<void> {
    await page.addInitScript(() => {
      window.localStorage.setItem("job-agent.msw", "on");
    });
  }

  test("the application review does not overflow and keeps its submit control", async ({
    page,
  }) => {
    await useFixtures(page);
    for (const width of [1440, 834, 700, 375]) {
      await page.setViewportSize({ width, height: 900 });
      await page.goto("/applications/app-1/review");
      await expect(page.locator("h1")).toBeVisible();
      await expect(reviewAnswers(page).first()).toBeVisible();
      await expect(
        page.getByRole("button", { name: "Submit application" }),
      ).toBeVisible();
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - window.innerWidth,
      );
      expect(overflow, `review overflow at ${width}px`).toBeLessThanOrEqual(0);
    }
  });
});

test.describe("blocked on F4 (application review features)", () => {
  // The review screen, approve/reject and answer editing are
  // built in phase F4. These tests are written now so the
  // responsive contract is explicit; they enable when the
  // review screen renders real content.
  for (const viewport of WIDTHS.slice(1)) {
    test.skip(`review, approve/reject and edit answers on ${viewport.name}`, async () => {
      // Requires /applications/$id/review with real content (F4).
    });
  }
});
