import { expect, test } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { resolve } from "node:path";
import AxeBuilder from "@axe-core/playwright";

test("owned SQL rows identify jobs and only confirmed evidence supplies a submitted date", async ({
  page,
}, info) => {
  execFileSync(
    resolve("../backend/.venv/bin/python"),
    ["-m", "tests.fixtures.application_list_seed"],
    {
      cwd: resolve(".."),
      env: { ...process.env, PYTHONPATH: resolve("../backend") },
      encoding: "utf8",
    },
  );
  await page.goto("/applications?company=Example%20Labs");
  const ready = page.getByRole("row").filter({ hasText: "List semantics role 0" });
  const submitted = page.getByRole("row").filter({ hasText: "List semantics role 1" });
  const uncertain = page.getByRole("row").filter({ hasText: "List semantics role 2" });
  await expect(ready).toContainText("Example Labs");
  await expect(ready).toContainText("Not submitted");
  await expect(ready.getByRole("link", { name: "Review and submit" })).toBeVisible();
  await expect(submitted).toContainText("Oct 4, 2026");
  await expect(uncertain).toContainText("Not submitted");
  await expect(uncertain.getByRole("link", { name: "Check submission" })).toBeVisible();
  await submitted.getByRole("button", { name: "View confirmation" }).click();
  await expect(page.getByRole("dialog")).toContainText(
    "Synthetic employer confirmed this application",
  );
  await page.keyboard.press("Escape");
  for (const width of [375, 834, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await expect(ready.getByText("List semantics role 0")).toBeVisible();
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
    ).toBe(true);
    const scan = await new AxeBuilder({ page }).analyze();
    expect(scan.violations).toEqual([]);
    await page.screenshot({
      path: info.outputPath(`applications-${width}.png`),
      fullPage: true,
    });
  }
  const sort = page.getByRole("combobox", { name: "Sort applications" });
  await sort.selectOption("submitted");
  await expect(page.getByRole("row").nth(1)).toContainText("List semantics role 1");
  await sort.focus();
  await page.keyboard.press("Tab");
  expect(await page.evaluate(() => document.activeElement?.tagName)).not.toBe("BODY");
});

test("global filters find a page-nine application and job details reuse its direct association", async ({
  page,
}) => {
  const seeded = JSON.parse(
    execFileSync(
      resolve("../backend/.venv/bin/python"),
      ["-m", "tests.fixtures.application_list_seed", "--global"],
      {
        cwd: resolve(".."),
        env: { ...process.env, PYTHONPATH: resolve("../backend") },
        encoding: "utf8",
      },
    ),
  ) as { BLOCKED: { application_id: string; job_id: string } };
  const requests: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === "/api/applications")
      requests.push(request.url());
  });
  await page.goto("/applications?company=PaginationFixture");
  await expect(
    page.getByRole("button", { name: "Load more applications" }),
  ).toBeVisible();
  await expect(page.getByText("Global semantics role 94", { exact: true })).toHaveCount(
    0,
  );
  await page.getByRole("combobox", { name: "Filter by status" }).click();
  await page.getByRole("option", { name: "Blocked", exact: true }).click();
  await expect(page.getByText("Global semantics role 94", { exact: true })).toBeVisible();
  await expect(page).toHaveURL(/status=BLOCKED/);
  await page.reload();
  await expect(page.getByText("Global semantics role 94", { exact: true })).toBeVisible();
  expect(
    requests.some((url) => new URL(url).searchParams.get("status") === "BLOCKED"),
  ).toBe(true);
  const before = await page.request.get(
    `/api/applications?job_id=${seeded.BLOCKED.job_id}`,
  );
  const beforeBody = (await before.json()) as { items: { id: string }[] };
  expect(beforeBody.items.map((item) => item.id)).toEqual([
    seeded.BLOCKED.application_id,
  ]);
  await page.goto(`/jobs/${seeded.BLOCKED.job_id}`);
  await expect(page.getByRole("region", { name: "Application status" })).toContainText(
    "Needs your input",
  );
  await expect(
    page.getByRole("button", { name: "Prepare application", exact: true }),
  ).toHaveCount(0);
  expect(
    requests.some(
      (url) => new URL(url).searchParams.get("job_id") === seeded.BLOCKED.job_id,
    ),
  ).toBe(true);
  const after = await page.request.get(
    `/api/applications?job_id=${seeded.BLOCKED.job_id}`,
  );
  expect(await after.json()).toEqual(beforeBody);
});
