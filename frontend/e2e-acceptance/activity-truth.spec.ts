import { test, expect } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { resolve } from "node:path";
import AxeBuilder from "@axe-core/playwright";

function seed() {
  return JSON.parse(
    execFileSync(
      resolve("../backend/.venv/bin/python"),
      ["-m", "tests.fixtures.work_item_seed"],
      {
        cwd: resolve(".."),
        env: { ...process.env, PYTHONPATH: `${resolve("../backend")}:${resolve("..")}` },
        encoding: "utf8",
      },
    ),
  ) as { application_id: string; answer_id: string };
}

test("persisted intervention survives duplicate/history events and clears after the real answer write", async ({
  page,
}, info) => {
  const seeded = seed();
  const events = Array.from({ length: 100 }, () => ({
    name: "jobs.discovered",
    occurred_at: "2020-01-01T00:00:00Z",
    candidate_id: "fixture",
    payload: {},
  }));
  events.push(
    ...Array.from({ length: 3 }, () => ({
      name: "application.needs_input",
      occurred_at: "2020-01-01T00:00:00Z",
      candidate_id: "fixture",
      payload: { application_id: seeded.application_id },
    })),
  );
  await page.route("**/api/events/stream**", (route) =>
    route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body: events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(""),
    }),
  );
  const initial = await page.request.get("/api/work-items");
  expect(initial.ok()).toBe(true);
  const items = (await initial.json()) as {
    items: { id: string; application_id: string; action_url: string }[];
    open_count: number;
  };
  const work = items.items.filter(
    (item) => item.application_id === seeded.application_id,
  );
  expect(work).toHaveLength(1);
  for (const route of ["/", "/jobs", "/profile", "/applications"]) {
    await page.goto(route);
    await expect(page.locator('header[role="banner"]')).not.toContainText(
      /Agent:\s*(Running|Idle|Paused)/,
    );
  }
  const section = page.getByRole("region", { name: "Needs your review" });
  const card = section.getByRole("listitem").filter({ hasText: "WorkNeedEmployer" });
  await expect(card).toHaveCount(1);
  await expect(card.getByRole("link", { name: "Answer question" })).toHaveAttribute(
    "href",
    work[0]!.action_url,
  );
  await page.reload();
  await expect(card).toHaveCount(1);
  for (const width of [375, 834, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
    ).toBe(true);
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
    await page.screenshot({
      path: info.outputPath(`activity-${width}.png`),
      fullPage: false,
    });
  }
  await card.getByRole("link", { name: "Answer question" }).click();
  await expect(page).toHaveURL(
    new RegExp(`/applications/${seeded.application_id}/review`),
  );
  await expect(
    page.getByRole("textbox", { name: "Your answer", exact: true }),
  ).toBeVisible();
  await page.getByRole("textbox", { name: "Your answer", exact: true }).fill("Two weeks");
  const saved = page.waitForResponse(
    (response) =>
      response.url().endsWith(`/answers/${seeded.answer_id}`) &&
      response.request().method() === "PATCH",
  );
  await page.getByRole("button", { name: "Save answer", exact: true }).click();
  expect((await saved).ok()).toBe(true);
  await expect
    .poll(async () => {
      const current = (await (
        await page.request.get("/api/work-items")
      ).json()) as typeof items;
      return current.items.some((item) => item.application_id === seeded.application_id);
    })
    .toBe(false);
  await page.goto("/applications");
  await expect(
    page.getByRole("region", { name: "Needs your review" }).getByText("WorkNeedEmployer"),
  ).toHaveCount(0);
  await page.route("**/api/events/stream**", (route) =>
    route.fulfill({ status: 503, body: "Fixture stream unavailable" }),
  );
  await page.goto("/profile");
  await expect(page.locator('header[role="banner"]')).not.toContainText(
    /Paused|reconnecting|Running/,
  );
});
