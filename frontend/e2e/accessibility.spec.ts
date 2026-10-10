/**
 * Accessibility baseline (spec §76), asserted
 * on the real shell.
 *
 * `axe` is a floor, not a ceiling: it cannot tell whether the
 * active route is marked, whether the tab order matches the
 * visual order, or whether status is conveyed without colour.
 * Those are asserted explicitly below and in `shell.spec.ts`.
 *
 * Pages are route-level code-split, so every test first waits
 * for the route's content (the h1) before asserting: axe run
 * against the loading fallback would report a missing heading
 * that never reaches a real user.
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

/** The primary nav order, as the tab order must match it. */
const NAV_ORDER = [
  "Dashboard",
  "Jobs",
  "Applications",
  "Profile",
  "Resumes",
  "Answer Bank",
  "Settings",
] as const;

/** Every route renders its h1 once its lazy chunk has loaded. */
async function waitForRouteContent(page: Page) {
  await expect(page.locator("h1")).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: /^Loading / })).toHaveCount(0);
}

test.describe("accessibility", () => {
  for (const path of ROUTES) {
    test(`${path} has no detectable a11y violations`, async ({ page }) => {
      await page.goto(path);
      await waitForRouteContent(page);
      await expect(page.getByRole("main")).toBeVisible();

      // All rules, including color-contrast: §37's palette must pass on its
      // own merits rather than by disabling the check.
      const results = await new AxeBuilder({ page }).analyze();

      const violations = results.violations.map((violation) => ({
        id: violation.id,
        impact: violation.impact,
        nodes: violation.nodes.length,
        help: violation.help,
      }));
      expect(violations).toEqual([]);
    });
  }

  test("every page has exactly one h1", async ({ page }) => {
    for (const path of ROUTES) {
      await page.goto(path);
      await expect(page.locator("h1")).toHaveCount(1);
    }
  });

  test("document declares a language", async ({ page }) => {
    await page.goto("/");
    await expect(page.locator("html")).toHaveAttribute("lang", /^[a-z]{2}(-[A-Za-z]+)?$/);
  });

  test("each page has one main landmark", async ({ page }) => {
    for (const path of ROUTES) {
      await page.goto(path);
      await expect(page.getByRole("main")).toHaveCount(1);
    }
  });

  test("interactive controls have accessible names", async ({ page }) => {
    for (const path of ROUTES) {
      await page.goto(path);
      await waitForRouteContent(page);
      const unnamed = await page.evaluate(() => {
        const nodes = Array.from(
          document.querySelectorAll<HTMLElement>(
            "button, a[href], input, select, textarea",
          ),
        );
        return (
          nodes
            // Radix renders a hidden native `select`/`input` beside each of
            // its composites, for native form participation and autofill.
            // They carry `aria-hidden="true"`, the browser never focuses
            // them, and nothing is announced for them, so they are not
            // controls a user can reach or hear. Counting them would
            // demand names and focus rings for nodes that are not in the
            // tab order at all.
            .filter((node) => node.getAttribute("aria-hidden") !== "true")
            .filter((node) => {
              const label =
                node.getAttribute("aria-label") ??
                (node.id
                  ? document.querySelector(`label[for="${CSS.escape(node.id)}"]`)
                      ?.textContent
                  : null) ??
                node.textContent ??
                "";
              return label.trim() === "";
            })
            .map((node) => `${node.tagName.toLowerCase()}#${node.id || "(no id)"}`)
        );
      });
      expect(unnamed, `unnamed controls on ${path}`).toEqual([]);
    }
  });

  test("tab order: skip link, primary nav in order, then page actions", async ({
    page,
  }) => {
    await page.goto("/");
    await waitForRouteContent(page);

    // The skip link is the first stop: a keyboard user must not
    // tab past seven nav items on every page.
    await page.keyboard.press("Tab");
    await expect(page.getByRole("link", { name: /skip to main content/i })).toBeFocused();

    // Then the primary nav, in the order it is rendered.
    const primary = page.getByRole("navigation", { name: "Primary", exact: true });
    for (const label of NAV_ORDER) {
      await page.keyboard.press("Tab");
      await expect(primary.getByRole("link", { name: label })).toBeFocused();
    }

    // Then the header's primary action.
    await page.keyboard.press("Tab");
    await expect(page.getByRole("button", { name: /pause agent/i })).toBeFocused();
  });

  test("every keyboard-reachable control shows a visible focus ring", async ({
    page,
  }) => {
    for (const path of ROUTES) {
      await page.goto(path);
      await waitForRouteContent(page);

      // Count the focusable, *visible* controls, modelling the
      // tab order: within a radio group only one radio (the
      // checked one, else the first) is a tab stop. Tabbing
      // past the last stop leaves the page, so the loop must
      // stop exactly at the real count.
      const focusableCount = await page.evaluate(() => {
        const selector = [
          "a[href]",
          "button:not([disabled])",
          "input:not([disabled])",
          "select:not([disabled])",
          "textarea:not([disabled])",
          "[tabindex]:not([tabindex='-1'])",
        ].join(", ");
        return (
          Array.from(document.querySelectorAll<HTMLElement>(selector))
            .filter((el) => el.getClientRects().length > 0)
            // Same reason as the naming test: an `aria-hidden` composite's
            // hidden native control is not a tab stop, so including it
            // would make the loop expect one press too many and then
            // report the document body as a control with no focus ring.
            .filter((el) => el.getAttribute("aria-hidden") !== "true")
            .filter((el) => {
              if (!(el instanceof HTMLInputElement) || el.type !== "radio") {
                return true;
              }
              const group = Array.from(
                document.querySelectorAll<HTMLInputElement>(
                  `input[type="radio"][name="${CSS.escape(el.name)}"]`,
                ),
              );
              const checked = group.find((radio) => radio.checked);
              return checked ? el === checked : el === group[0];
            }).length
        );
      });
      expect(focusableCount, `focusable controls on ${path}`).toBeGreaterThan(0);

      for (let i = 0; i < focusableCount; i++) {
        await page.keyboard.press("Tab");
        const outline = await page.evaluate(() => {
          const el = document.activeElement as HTMLElement | null;
          if (!el) return null;
          const style = getComputedStyle(el);
          return { style: style.outlineStyle, width: style.outlineWidth };
        });
        expect(outline, `focus ring at stop ${i + 1} on ${path}`).not.toBeNull();
        expect(outline?.style, `focus ring style at stop ${i + 1} on ${path}`).not.toBe(
          "none",
        );
        expect(
          parseFloat(outline?.width ?? "0"),
          `focus ring width at stop ${i + 1} on ${path}`,
        ).toBeGreaterThan(0);
      }
    }
  });

  test("agent status is conveyed by text and shape, never colour alone", async ({
    page,
  }) => {
    await page.goto("/");
    await waitForRouteContent(page);

    const status = page.locator('p[aria-live="polite"]').filter({ hasText: "Agent:" });
    await expect(status).toBeVisible();

    // The text label is the accessible content: the glyph is
    // aria-hidden decoration, so the state survives monochrome
    // rendering and is announced to screen readers.
    await expect(status).toHaveText(/Agent:\s*(Idle|Running|Needs your input|Paused)/);
    const glyph = status.locator("span[aria-hidden='true']").first();
    await expect(glyph).toBeVisible();
    // A distinct shape per state, not an empty span.
    const glyphText = await glyph.textContent();
    expect(glyphText?.trim()).toMatch(/[○◐▲❙]/);
  });
});
