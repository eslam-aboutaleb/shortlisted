/**
 * Accessibility baseline (sub-plan 1.5.6), asserted on the real shell.
 *
 * `axe` is a floor, not a ceiling: it cannot tell whether the active route is
 * marked, or whether status is conveyed without colour. Those are asserted
 * explicitly in `shell.spec.ts`.
 */

import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

const ROUTES = [
  "/",
  "/jobs",
  "/applications",
  "/profile",
  "/resumes",
  "/answer-bank",
  "/settings",
];

test.describe("accessibility", () => {
  for (const path of ROUTES) {
    test(`${path} has no detectable a11y violations`, async ({ page }) => {
      await page.goto(path);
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
    await page.goto("/");
    const unnamed = await page.evaluate(() => {
      const nodes = Array.from(
        document.querySelectorAll<HTMLElement>(
          "button, a[href], input, select, textarea",
        ),
      );
      return nodes
        .filter((node) => {
          const label =
            node.getAttribute("aria-label") ??
            (node.id
              ? document.querySelector(`label[for="${CSS.escape(node.id)}"]`)?.textContent
              : null) ??
            node.textContent ??
            "";
          return label.trim() === "";
        })
        .map((node) => `${node.tagName.toLowerCase()}#${node.id || "(no id)"}`);
    });
    expect(unnamed).toEqual([]);
  });
});
