/**
 * Onboarding responsive behaviour (issue #37).
 *
 * The minimal first-value path on the widths a first run actually
 * happens on: a phone (375px), a tablet (834px) and a desktop
 * (1440px). The two-step indicator is the whole funnel - there is no
 * horizontal eight-step breadcrumb to overflow a small screen - and
 * the flow is completable from the keyboard: every control is
 * reachable and operable without a pointer, including the CV upload.
 * axe audits both steps against WCAG 2.1 AA.
 */

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

/** Opt the page into the MSW worker before any app code runs. */
async function enableMocking(page: Page) {
  await page.addInitScript(() => {
    window.localStorage.setItem("job-agent.msw", "on");
  });
}

const CV = "e2e/fixtures/cv.pdf";

const WIDTHS = [
  { name: "mobile", width: 375, height: 812 },
  { name: "tablet", width: 834, height: 1112 },
  { name: "desktop", width: 1440, height: 900 },
] as const;

test.beforeEach(async ({ page }) => {
  await enableMocking(page);
});

test.describe("first use at every width", () => {
  for (const viewport of WIDTHS) {
    test(`the two-step path fits ${viewport.name} (${viewport.width}px) with no eight-step breadcrumb`, async ({
      page,
    }) => {
      await page.setViewportSize({ width: viewport.width, height: viewport.height });
      await page.goto("/onboarding/1");
      await expect(
        page.getByRole("heading", { level: 2, name: "Upload your CV" }),
      ).toBeVisible();

      // The progress indicator is the retired funnel's replacement:
      // exactly two steps, named, never an eight-step strip.
      const progress = page.getByRole("navigation", { name: "Onboarding progress" });
      await expect(progress).toBeVisible();
      await expect(progress.getByRole("listitem")).toHaveCount(2);
      await expect(progress.getByRole("link", { name: "Your CV" })).toBeVisible();
      await expect(progress.getByRole("link", { name: "Your search" })).toBeVisible();

      // No horizontal overflow at any first-use width.
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - window.innerWidth,
      );
      expect(overflow).toBeLessThanOrEqual(0);

      // Step 2 keeps the same contract.
      await page.goto("/onboarding/2");
      await expect(
        page.getByRole("heading", { level: 2, name: "Describe the work you want" }),
      ).toBeVisible();
      const stepTwoOverflow = await page.evaluate(
        () => document.documentElement.scrollWidth - window.innerWidth,
      );
      expect(stepTwoOverflow).toBeLessThanOrEqual(0);
    });
  }
});

test.describe("keyboard-only completion", () => {
  test("upload, describe, and start without a pointer", async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 812 });
    await page.goto("/onboarding/1");

    // The file input is keyboard-reachable: it is in the tab order
    // with an accessible name, and the browser's file picker is what
    // Enter would open. Playwright cannot drive the native picker, so
    // the file is set directly - the keyboard property asserted here
    // is focusability, not the picker's own chrome.
    const fileInput = page.locator("#cv-file");
    await fileInput.focus();
    await expect(fileInput).toBeFocused();
    await page.setInputFiles("#cv-file", CV);
    await expect(page.getByTestId("extraction-review")).toBeVisible();
    await expect(page.getByText("Eslam Aboutaleb")).toBeVisible();

    // Continue is a real button: keyboard focus and Enter activate it.
    await page.getByRole("button", { name: "Continue" }).focus();
    await page.keyboard.press("Enter");
    await expect(
      page.getByRole("heading", { level: 2, name: "Describe the work you want" }),
    ).toBeVisible();

    // The description field takes typed input; a multiline field
    // keeps Enter for a newline, so its action is the submit button
    // next in the tab order.
    await page.getByLabel("Desired work").focus();
    await page.keyboard.type("remote AI engineer");
    await page.getByRole("button", { name: "Use this description" }).focus();
    await page.keyboard.press("Enter");
    await expect(page.getByTestId("preflight-panel")).toContainText("Target role set.");

    // Starting the search is a keyboard activation too.
    await page.getByRole("button", { name: "Start job search" }).focus();
    await page.keyboard.press("Enter");
    await expect(
      page.getByRole("heading", { level: 1, name: "Onboarding complete" }),
    ).toBeVisible();
  });
});

test.describe("axe on the first-use path", () => {
  for (const path of ["/onboarding/1", "/onboarding/2"] as const) {
    test(`${path} has no detectable WCAG 2.1 AA violations at 375px`, async ({
      page,
    }) => {
      await page.setViewportSize({ width: 375, height: 812 });
      await page.goto(path);
      await expect(
        page.getByRole("heading", { level: 1, name: "Onboarding" }),
      ).toBeVisible();
      const results = await new AxeBuilder({ page })
        .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
        .analyze();
      expect(results.violations).toEqual([]);
    });
  }
});
