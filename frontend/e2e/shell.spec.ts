/**
 * E2E: every route loads, the shell is accessible, and nothing leaks.
 *
 * These run against the real API and the real dev server, not mocks. Phase 1
 * routes legitimately return 501, so the assertions are about the shell's
 * behaviour around them: real states, honest errors, working navigation.
 */

import { expect, test } from "@playwright/test";

/** The SPA and the API are different origins; these tests talk to the API. */
const API_BASE = `http://127.0.0.1:${process.env.E2E_API_PORT ?? 8010}`;

const ROUTES = [
  { path: "/", heading: "Dashboard", empty: /no runs yet/i },
  { path: "/jobs", heading: "Jobs", empty: /no jobs discovered/i },
  { path: "/applications", heading: "Applications", empty: /no applications/i },
  { path: "/profile", heading: "Profile", empty: /no profile yet/i },
  { path: "/resumes", heading: "Resumes", empty: /no resumes/i },
  { path: "/answer-bank", heading: "Answer Bank", empty: /no saved answers/i },
  { path: "/settings", heading: "Settings", empty: /nothing configured/i },
] as const;

test.describe("shell", () => {
  test("renders landmarks and the skip link", async ({ page }) => {
    await page.goto("/");
    await expect(page.getByRole("banner")).toBeVisible();
    await expect(page.getByRole("main")).toBeVisible();
    await expect(
      page.getByRole("navigation", { name: "Primary", exact: true }),
    ).toBeAttached();

    const skip = page.getByRole("link", { name: /skip to main content/i });
    await expect(skip).toHaveCount(1);
    await page.keyboard.press("Tab");
    await expect(skip).toBeFocused();
  });

  test("navigates through every primary nav item", async ({ page }) => {
    await page.goto("/");
    const nav = page.getByRole("navigation", { name: "Primary", exact: true });
    for (const route of ROUTES) {
      await nav.getByRole("link", { name: route.heading }).first().click();
      await expect(
        page.getByRole("heading", { level: 1, name: route.heading }),
      ).toBeVisible();
      await expect(
        nav.getByRole("link", { name: route.heading }).first(),
      ).toHaveAttribute("aria-current", "page");
    }
  });

  test("shows a visible focus ring on keyboard navigation", async ({ page }) => {
    await page.goto("/");
    await page.keyboard.press("Tab");
    await page.keyboard.press("Tab");
    const outline = await page.evaluate(() => {
      const el = document.activeElement;
      if (!el) return null;
      const style = getComputedStyle(el);
      return { width: style.outlineWidth, style: style.outlineStyle };
    });
    expect(outline).not.toBeNull();
    expect(outline?.style).not.toBe("none");
    expect(parseFloat(outline?.width ?? "0")).toBeGreaterThan(0);
  });

  test("pause control toggles state", async ({ page }) => {
    await page.goto("/");
    const pause = page.getByRole("button", { name: /pause agent/i });
    await expect(pause).toHaveAttribute("aria-pressed", "false");
    await pause.click();
    await expect(page.getByRole("button", { name: /resume agent/i })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  test("reports agent status as text", async ({ page }) => {
    await page.goto("/");
    // The live region is the <p>, which carries the glyph, the "Agent:" label
    // and the value as sibling spans.
    const status = page.locator('p[aria-live="polite"]').filter({ hasText: "Agent:" });
    await expect(status).toBeVisible();
    await expect(status).toHaveText(/Agent:\s*(Idle|Running|Needs your input|Paused)/);
    // Never colour alone: a textual state is always present.
    await expect(status).not.toHaveText(/Agent:\s*$/);
  });
});

test.describe("routes", () => {
  for (const route of ROUTES) {
    test(`${route.path} loads with a real empty state`, async ({ page }) => {
      const response = await page.goto(route.path);
      expect(response?.status()).toBeLessThan(400);
      await expect(
        page.getByRole("heading", { level: 1, name: route.heading }),
      ).toBeVisible();
      // A blank screen is the failure mode this asserts against.
      await expect(page.getByText(route.empty)).toBeVisible();
    });
  }
});

test.describe("api surface", () => {
  test("health is reachable from the browser", async ({ request }) => {
    const response = await request.get(`${API_BASE}/api/health`);
    expect(response.status()).toBe(200);
    const body = (await response.json()) as { status: string };
    expect(body.status).toBe("ok");
  });

  test("readiness reports dependencies", async ({ request }) => {
    const response = await request.get(`${API_BASE}/api/health/ready`);
    expect([200, 503]).toContain(response.status());
    const body = (await response.json()) as {
      dependencies: Array<{ name: string }>;
    };
    const names = body.dependencies.map((d) => d.name);
    expect(names).toEqual(expect.arrayContaining(["database", "redis", "llm_gateway"]));
  });

  test("a scaffold route returns 501 with a stable problem body", async ({ request }) => {
    // `/api/jobs` is deliberately not here: Plan 06 replaced that scaffold
    // with a real router, and the test below asserts it is gone.
    const response = await request.get(`${API_BASE}/api/answer-bank`);
    expect(response.status()).toBe(501);
    const body = (await response.json()) as { code: string; type: string };
    expect(body.code).toBe("not_implemented");
    expect(body.type).toContain("not_implemented");
  });

  test("a replaced scaffold is served, not shadowed by a 501", async ({ request }) => {
    for (const path of ["/api/jobs", "/api/dashboard/summary"]) {
      const response = await request.get(`${API_BASE}${path}`);
      expect(response.status(), path).toBe(200);
    }
  });

  test("responses carry a trace id", async ({ request }) => {
    const response = await request.get(`${API_BASE}/api/health`, {
      headers: { "X-Trace-Id": "e2e-trace" },
    });
    expect(response.headers()["x-trace-id"]).toBe("e2e-trace");
  });

  test("no console errors on the dashboard", async ({ page }) => {
    const errors: string[] = [];
    page.on("console", (message) => {
      if (message.type() === "error") errors.push(message.text());
    });
    page.on("pageerror", (error) => errors.push(error.message));
    await page.goto("/");
    await expect(page.getByRole("main")).toBeVisible();
    // A 501 fetch is expected in Phase 1; an unhandled throw is not.
    expect(errors.filter((e) => !e.includes("501"))).toEqual([]);
  });
});
