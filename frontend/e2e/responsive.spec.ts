/**
 * Responsive behaviour (spec §77).
 *
 * Desktop is the primary experience: the sidebar carries
 * the navigation. Below the `md` breakpoint the sidebar
 * yields to the mobile bottom bar, which must be fully
 * keyboard- and screen-reader-usable, and every page
 * must render without horizontal overflow.
 *
 * The browser automation view may remain desktop-focused,
 * but it must degrade gracefully: a clear message, never
 * a broken layout.
 *
 * Review/approve/reject and answer editing are the F4
 * application-review features; those interactions are
 * skipped until that phase lands (the routes exist as
 * placeholders today).
 */

import { expect, test } from "@playwright/test";

const NAV_ORDER = [
  "Dashboard",
  "Jobs",
  "Applications",
  "Profile",
  "Resumes",
  "Answer Bank",
  "Settings",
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
  "/applications",
  "/profile",
  "/resumes",
  "/answer-bank",
  "/settings",
  "/analytics",
] as const;

test.describe("layout breakpoints", () => {
  // The shell switches at Tailwind's `md` breakpoint
  // (768px): from there up the sidebar carries the
  // navigation; below it the compact bottom bar takes
  // over. A tablet (834px) keeps the sidebar.
  test("desktop shows the sidebar and hides the bottom bar", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/");
    await expect(page.locator("h1")).toBeVisible();
    await expect(page.getByRole("navigation", { name: "Primary", exact: true })).toBeVisible();
    await expect(
      page.getByRole("navigation", { name: "Primary (compact)" }),
    ).toBeHidden();
  });

  test("tablet (834px) keeps the sidebar", async ({ page }) => {
    await page.setViewportSize({ width: 834, height: 1112 });
    await page.goto("/");
    await expect(page.locator("h1")).toBeVisible();
    await expect(page.getByRole("navigation", { name: "Primary", exact: true })).toBeVisible();
    await expect(
      page.getByRole("navigation", { name: "Primary (compact)" }),
    ).toBeHidden();
  });

  for (const viewport of WIDTHS.slice(2)) {
    test(`${viewport.name} (${viewport.width}px) moves navigation to the bottom bar`, async ({
      page,
    }) => {
      await page.setViewportSize({
        width: viewport.width,
        height: viewport.height,
      });
      await page.goto("/");
      await expect(page.locator("h1")).toBeVisible();
      // The sidebar is display:none below md; the compact
      // bar takes over. Both landmarks exist, only one shows.
      await expect(page.getByRole("navigation", { name: "Primary", exact: true })).toBeHidden();
      const bottom = page.getByRole("navigation", { name: "Primary (compact)" });
      await expect(bottom).toBeVisible();
      for (const label of NAV_ORDER) {
        await expect(bottom.getByRole("link", { name: label })).toBeVisible();
      }
    });
  }
});

test.describe("mobile bottom bar", () => {
  test.use({ viewport: { width: 375, height: 667 } });

  test("is keyboard-navigable in nav order", async ({ page }) => {
    await page.goto("/");
    await expect(page.locator("h1")).toBeVisible();

    // Tab through the whole page, collecting the focused
    // control's name. The bottom bar is the last region in
    // the DOM, so its seven links are the final seven stops.
    const focused: string[] = [];
    for (let i = 0; i < 50; i++) {
      await page.keyboard.press("Tab");
      const name = await page.evaluate(() => {
        const el = document.activeElement as HTMLElement | null;
        if (!el || el === document.body) return null;
        return (
          el.getAttribute("aria-label") ?? el.textContent?.trim() ?? null
        );
      });
      if (name === null) break;
      focused.push(name);
    }
    expect(focused.slice(-7)).toEqual([...NAV_ORDER]);
  });

  test("marks the active route with aria-current", async ({ page }) => {
    await page.goto("/jobs");
    await expect(page.locator("h1")).toBeVisible();
    const bottom = page.getByRole("navigation", { name: "Primary (compact)" });
    await expect(
      bottom.getByRole("link", { name: "Jobs" }),
    ).toHaveAttribute("aria-current", "page");
    for (const label of NAV_ORDER) {
      if (label === "Jobs") continue;
      await expect(
        bottom.getByRole("link", { name: label }),
      ).not.toHaveAttribute("aria-current");
    }
  });

  test("navigates to a route when a bar item is activated", async ({
    page,
  }) => {
    await page.goto("/");
    await expect(page.locator("h1")).toBeVisible();
    const bottom = page.getByRole("navigation", { name: "Primary (compact)" });
    await bottom.getByRole("link", { name: "Settings" }).click();
    await expect(
      page.getByRole("heading", { level: 1, name: "Settings" }),
    ).toBeVisible();
  });

  test("pause/resume control works by touch and reports state", async ({
    page,
  }) => {
    await page.goto("/");
    await expect(page.locator("h1")).toBeVisible();
    const pause = page.getByRole("button", { name: /pause agent/i });
    await expect(pause).toHaveAttribute("aria-pressed", "false");
    await pause.click();
    await expect(page.getByRole("button", { name: /resume agent/i })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    // The state change is announced, not merely visual.
    await expect(page.locator('span[aria-live="polite"]')).toHaveText(
      "Pause requested",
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
